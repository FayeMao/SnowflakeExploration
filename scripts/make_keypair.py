"""Create an RSA key pair for Snowflake key-pair auth (works on Windows/macOS/Linux).

    python scripts/make_keypair.py runner     # -> keys/runner_rsa_key.p8 (+ .pub)
    python scripts/make_keypair.py grafana

Prints the public key body to paste into RSA_PUBLIC_KEY in sql/00_account_setup.sql.
The private key stays in keys/ (git-ignored). Never commit or share it.
"""
from __future__ import annotations

import os
import re
import sys

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

# Always the repo's git-ignored keys/ folder, wherever the script is run from.
KEYS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "keys"))


def main() -> None:
    name = sys.argv[1] if len(sys.argv) > 1 else "runner"
    if not re.fullmatch(r"[A-Za-z0-9_-]+", name):
        sys.exit(f"key name must be letters, digits, _ or -, got {name!r}")
    os.makedirs(KEYS_DIR, exist_ok=True)
    priv_path = os.path.join(KEYS_DIR, f"{name}_rsa_key.p8")
    pub_path = os.path.join(KEYS_DIR, f"{name}_rsa_key.pub")
    if os.path.exists(priv_path):
        sys.exit(f"{priv_path} already exists; delete it first if you really want a new key")

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    with open(priv_path, "wb") as f:
        f.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                  serialization.NoEncryption()))
    pub = key.public_key().public_bytes(serialization.Encoding.PEM,
                                        serialization.PublicFormat.SubjectPublicKeyInfo)
    with open(pub_path, "wb") as f:
        f.write(pub)

    body = "".join(line for line in pub.decode().splitlines() if "-----" not in line)
    print(f"private key: {priv_path}\npublic key:  {pub_path}\n")
    print("Paste this into RSA_PUBLIC_KEY = '...':\n")
    print(body)


if __name__ == "__main__":
    main()
