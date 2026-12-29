"""Runs before the program. Windows only keeps the certificate authorities it has already
needed, so a site can be refused on a new computer: the usual list is added to them."""

import os

import certifi

os.environ.setdefault("SSL_CERT_FILE", certifi.where())
