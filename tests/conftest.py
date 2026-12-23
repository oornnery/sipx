"""Certificates for the TLS tests, made by the ``openssl`` command."""

import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest


@dataclass(frozen=True)
class Certificates:
    """``ca`` signed ``cert``, which is valid only for the name ``localhost``."""

    ca: str
    cert: str
    key: str
    other_ca: str


def _openssl(folder: Path, *arguments: str) -> None:
    subprocess.run(  # noqa: S603
        ["openssl", *arguments],  # noqa: S607
        cwd=folder,
        check=True,
        capture_output=True,
    )


@pytest.fixture(scope="session")
def certificates(tmp_path_factory) -> Certificates:
    folder = tmp_path_factory.mktemp("tls")
    (folder / "openssl.cnf").write_text(
        "[req]\ndistinguished_name = dn\n[dn]\n"
        "[ca]\nbasicConstraints = critical, CA:TRUE\n"
        "keyUsage = critical, keyCertSign\nsubjectKeyIdentifier = hash\n"
        "[leaf]\nsubjectAltName = DNS:localhost\n"
        "subjectKeyIdentifier = hash\nauthorityKeyIdentifier = keyid\n"
    )
    new = ("req", "-config", "openssl.cnf", "-nodes", "-newkey", "ec")
    new += ("-pkeyopt", "ec_paramgen_curve:prime256v1")
    for name in ("ca", "other"):
        _openssl(
            folder, *new, "-x509", "-days", "2", "-extensions", "ca",
            "-subj", f"/CN=sipx test {name}",
            "-keyout", f"{name}.key", "-out", f"{name}.crt",
        )  # fmt: skip
    _openssl(
        folder,
        *new,
        "-subj",
        "/CN=sipx test",
        "-keyout",
        "leaf.key",
        "-out",
        "leaf.csr",
    )
    _openssl(
        folder, "x509", "-req", "-in", "leaf.csr", "-CA", "ca.crt", "-CAkey", "ca.key",
        "-set_serial", "1", "-days", "2", "-extfile", "openssl.cnf",
        "-extensions", "leaf", "-out", "leaf.crt",
    )  # fmt: skip
    return Certificates(
        *(
            str(folder / name)
            for name in ("ca.crt", "leaf.crt", "leaf.key", "other.crt")
        )
    )
