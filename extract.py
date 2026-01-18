#!/usr/bin/env python3
"""
Granola Transcript Exporter

Export ALL your Granola.app meeting transcripts to markdown files.
Uses local cache when available, fetches from API for the rest.

Requirements:
- macOS with Granola.app installed and logged in
- Python 3.7+

Usage:
    python3 extract_all_granola.py

Output:
    ~/transcripts/YYYY-MM-DD_Meeting Title.md

Author: github.com/tomcupr
License: MIT
"""

import json
import os
import sys
import time
import urllib.request
import urllib.error
import gzip
from datetime import datetime
from pathlib import Path

# =============================================================================
# CONFIGURATION
# =============================================================================

# Granola app data paths (macOS)
SUPABASE_PATH = Path.home() / "Library/Application Support/Granola/supabase.json"
CACHE_PATH = Path.home() / "Library/Application Support/Granola/cache-v3.json"
OUTPUT_DIR = Path.home() / "transcripts"

# Granola API configuration
API_BASE = "https://api.granola.ai/v1"
COGNITO_URL = "https://cognito-idp.us-east-1.amazonaws.com/"
COGNITO_CLIENT_ID = "13h6pombjhla0drs0pl4q4cu56"

# X-Client-Version header - IMPORTANT!
# This must match your installed Granola version.
# To find your version: Open Granola → Menu → About Granola
# If the API returns "Unsupported client", update this value.
CLIENT_VERSION = "6.491.0"


def load_auth():
    """Load authentication tokens from supabase.json

    Supports both legacy Cognito tokens and newer WorkOS tokens.
    """
    with open(SUPABASE_PATH) as f:
        data = json.load(f)

    # Try WorkOS tokens first (newer auth system)
    if 'workos_tokens' in data:
        workos = json.loads(data.get('workos_tokens', '{}'))
        return {
            'access_token': workos.get('access_token', ''),
            'refresh_token': workos.get('refresh_token', ''),
            'obtained_at': workos.get('obtained_at', 0),
            'auth_type': 'workos'
        }

    # Fall back to Cognito tokens (legacy)
    cognito = json.loads(data.get('cognito_tokens', '{}'))
    return {
        'access_token': cognito.get('access_token', ''),
        'refresh_token': cognito.get('refresh_token', ''),
        'obtained_at': cognito.get('obtained_at', 0),
        'auth_type': 'cognito'
    }


def check_workos_token_valid(access_token):
    """Check if a WorkOS JWT token is still valid by examining its expiry.

    Returns (is_valid, minutes_remaining) tuple.
    """
    import base64
    try:
        parts = access_token.split('.')
        if len(parts) != 3:
            return False, 0
        # Add padding if needed for base64 decoding
        payload = parts[1] + '=' * (4 - len(parts[1]) % 4)
        decoded = json.loads(base64.urlsafe_b64decode(payload))
        exp = decoded.get('exp', 0)
        now = int(time.time())
        remaining_minutes = (exp - now) // 60
        return exp > now, remaining_minutes
    except Exception:
        return False, 0


def refresh_cognito_token(refresh_token):
    """Refresh the Cognito access token"""
    headers = {
        "Content-Type": "application/x-amz-json-1.1",
        "X-Amz-Target": "AWSCognitoIdentityProviderService.InitiateAuth"
    }
    payload = {
        "AuthFlow": "REFRESH_TOKEN_AUTH",
        "ClientId": COGNITO_CLIENT_ID,
        "AuthParameters": {
            "REFRESH_TOKEN": refresh_token
        }
    }

    req = urllib.request.Request(
        COGNITO_URL,
        data=json.dumps(payload).encode('utf-8'),
        headers=headers,
        method='POST'
    )

    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            result = json.loads(resp.read().decode('utf-8'))
            if 'AuthenticationResult' in result:
                return result['AuthenticationResult']['AccessToken']
    except Exception as e:
        print(f"Failed to refresh token: {e}")
    return None


def load_cache():
    """Load documents and local transcripts from cache"""
    with open(CACHE_PATH) as f:
        data = json.load(f)

    cache = json.loads(data['cache'])
    state = cache['state']

    return {
        'documents': state.get('documents', {}),
        'transcripts': state.get('transcripts', {})
    }


def fetch_transcript(doc_id, token):
    """Fetch transcript from API for a specific document"""
    url = f"{API_BASE}/get-document-transcript"
    headers = {
        'Authorization': f'Bearer {token}',
        'Content-Type': 'application/json',
        'X-Client-Version': CLIENT_VERSION,
        'Accept-Encoding': 'gzip'
    }
    payload = json.dumps({"document_id": doc_id}).encode('utf-8')

    req = urllib.request.Request(url, data=payload, headers=headers, method='POST')

    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            # Handle gzip compression
            if resp.headers.get('Content-Encoding') == 'gzip':
                content = gzip.decompress(resp.read())
            else:
                content = resp.read()

            data = json.loads(content.decode('utf-8'))

            # API returns list directly or dict with transcript key
            if isinstance(data, list):
                return data
            elif isinstance(data, dict):
                if 'transcript' in data:
                    return data['transcript']
                elif 'message' in data:
                    return {'error': data['message']}
            return data

    except urllib.error.HTTPError as e:
        return {'error': f'HTTP {e.code}', 'message': e.read().decode('utf-8')[:200]}
    except Exception as e:
        return {'error': str(e)}


def format_transcript_md(doc, segments):
    """Format transcript as markdown"""
    title = doc.get('title', 'Untitled') or 'Untitled'
    created_at = doc.get('created_at', '')
    doc_id = doc.get('id', '')

    lines = [
        f"# {title}",
        "",
        f"**Date:** {created_at[:10] if created_at else 'Unknown'}",
        f"**ID:** {doc_id}",
        "",
        "---",
        "",
        "## Transcript",
        ""
    ]

    # Sort segments by timestamp
    sorted_segments = sorted(segments, key=lambda s: s.get('start_timestamp', ''))

    for seg in sorted_segments:
        start = seg.get('start_timestamp', '')[:19].replace('T', ' ')
        source = seg.get('source', 'unknown')
        text = seg.get('text', '')

        if source in ('microphone', 'mic'):
            speaker = "**You**"
        else:
            speaker = "**Speaker**"

        if text.strip():
            lines.append(f"[{start}] {speaker}: {text}")

    return '\n'.join(lines)


def safe_filename(title, date_str):
    """Create a safe filename from title and date"""
    safe_title = "".join(c if c.isalnum() or c in ' -_' else '_' for c in title)[:60]
    safe_title = safe_title.strip()
    if not safe_title:
        safe_title = "Untitled"
    return f"{date_str}_{safe_title}.md"


def main():
    print("=" * 60)
    print("Granola Transcript Extractor")
    print("=" * 60)
    print()

    # Create output directory
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    print(f"Output directory: {OUTPUT_DIR}")
    print()

    # Load auth and get token
    print("Loading authentication...")
    auth = load_auth()
    auth_type = auth.get('auth_type', 'cognito')
    print(f"Auth type: {auth_type}")

    if auth_type == 'workos':
        # WorkOS: use access token directly if valid
        token = auth.get('access_token', '')
        if not token:
            print("ERROR: No access token found. Make sure Granola is logged in.")
            sys.exit(1)

        is_valid, remaining = check_workos_token_valid(token)
        if not is_valid:
            print("ERROR: WorkOS token has expired. Please open Granola to refresh your session.")
            sys.exit(1)
        print(f"WorkOS token valid for {remaining} more minutes")
        print(f"Token: {token[:40]}...")
    else:
        # Cognito: refresh the token
        if not auth['refresh_token']:
            print("ERROR: No refresh token found. Make sure Granola is logged in.")
            sys.exit(1)

        print("Refreshing access token...")
        token = refresh_cognito_token(auth['refresh_token'])
        if not token:
            print("ERROR: Failed to refresh token. Try logging in to Granola again.")
            sys.exit(1)
        print(f"Token refreshed: {token[:40]}...")
    print()

    # Load cache
    print("Loading local cache...")
    cache = load_cache()
    documents = cache['documents']
    local_transcripts = cache['transcripts']

    # Filter to documents with titles (real meetings)
    meetings = {
        doc_id: doc for doc_id, doc in documents.items()
        if doc.get('title')
    }

    print(f"Total meetings found: {len(meetings)}")
    print(f"Meetings with local transcripts: {len([k for k in meetings if k in local_transcripts and local_transcripts[k]])}")
    print()

    # Process all meetings
    stats = {'local': 0, 'remote': 0, 'empty': 0, 'error': 0}

    sorted_meetings = sorted(
        meetings.items(),
        key=lambda x: x[1].get('created_at', ''),
        reverse=True
    )

    for i, (doc_id, doc) in enumerate(sorted_meetings):
        title = doc.get('title', 'Untitled')[:50]
        created = doc.get('created_at', '')[:10]

        print(f"[{i+1}/{len(meetings)}] {created} | {title}...", end=" ", flush=True)

        # Check for local transcript first
        local_segs = local_transcripts.get(doc_id, [])

        if local_segs:
            segments = local_segs
            source = "LOCAL"
            stats['local'] += 1
        else:
            # Fetch from API
            result = fetch_transcript(doc_id, token)

            if isinstance(result, dict) and 'error' in result:
                print(f"ERROR ({result.get('error')})")
                stats['error'] += 1
                continue
            elif isinstance(result, list) and result:
                segments = result
                source = "REMOTE"
                stats['remote'] += 1
            else:
                print("EMPTY")
                stats['empty'] += 1
                continue

        # Save to markdown file
        filename = safe_filename(title, created)
        filepath = OUTPUT_DIR / filename

        # Handle duplicates
        counter = 1
        while filepath.exists():
            base, ext = os.path.splitext(filename)
            filepath = OUTPUT_DIR / f"{base}_{counter}{ext}"
            counter += 1

        content = format_transcript_md(doc, segments)
        with open(filepath, 'w', encoding='utf-8') as f:
            f.write(content)

        word_count = sum(len(seg.get('text', '').split()) for seg in segments)
        print(f"{source} ({len(segments)} segments, {word_count} words)")

        # Rate limiting for remote fetches
        if source == "REMOTE":
            time.sleep(0.3)

    print()
    print("=" * 60)
    print("EXTRACTION COMPLETE")
    print("=" * 60)
    print(f"Local cache:     {stats['local']}")
    print(f"Remote API:      {stats['remote']}")
    print(f"Empty/No data:   {stats['empty']}")
    print(f"Errors:          {stats['error']}")
    print(f"Total exported:  {stats['local'] + stats['remote']}")
    print()
    print(f"Output directory: {OUTPUT_DIR}")


if __name__ == "__main__":
    main()
