"""Fake credentials for tests. Set before main.py is imported.

Nothing in this file is a real token, API key, or service-account key.
"""

import json
import os

os.environ["TELEGRAM_TOKEN"] = "999999999:AAFAKETOKENFORTESTS_DO_NOT_USE_0001"
os.environ["GEMINI_KEY"] = "AIzaFAKEGEMINIKEYFORTESTS0000000000000"
os.environ["GOOGLE_CREDS"] = json.dumps(
    {
        "type": "service_account",
        "project_id": "fake-project",
        "private_key_id": "fake-key-id",
        "private_key": (
            "-----BEGIN PRIVATE KEY-----\n"
            "ZmFrZS1wcml2YXRlLWtleQ==\n"
            "-----END PRIVATE KEY-----\n"
        ),
        "client_email": "fake-bot@example.com",
        "client_id": "000000000000000000000",
        "token_uri": "https://oauth2.googleapis.com/token",
    }
)
