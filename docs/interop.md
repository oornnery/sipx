# Interop lab

Asterisk and SIPp to run the examples against. Lab use only. The containers
use host networking, so this is for a Linux host, and Asterisk listens on
port 5060 (UDP and TCP) and 5061 (TLS) on every interface.

| What            | Where                                                  |
| --------------- | ------------------------------------------------------ |
| Users           | `1001` and `1002`, passwords from `.env`               |
| `sip:600@host`  | echo                                                   |
| `sip:700@host`  | a tone, then up to four digits (or `#`), sent back     |
| `sip:1001@host` | calls the user registered as `1001` (same for `1002`)  |

## Start

Create a `.env` file (git ignores it) next to `compose.yml`, with a lab
password of your own for each user:

```text
LAB_PASSWORD_1001=<a password>
LAB_PASSWORD_1002=<another password>
```

```bash
docker compose up --build asterisk
```

`docker compose down` stops it.

## Examples against Asterisk

In another shell, with the password you put in `.env` for `1001`:

```bash
export SIPX_AOR=sip:1001@127.0.0.1
export SIPX_PASSWORD=<LAB_PASSWORD_1001>

uv run python examples/register.py
uv run python examples/options.py sip:600@127.0.0.1
uv run python examples/trace.py sip:600@127.0.0.1
uv run python examples/call.py sip:600@127.0.0.1 --dtmf 123 --hold
uv run python examples/call.py sip:700@127.0.0.1 --dtmf 42#
uv run python examples/presence.py watch sip:1002@127.0.0.1 presence
uv run python examples/presence.py watch sip:1002@127.0.0.1 dialog
uv run --with sounddevice python examples/soundcard.py sip:600@127.0.0.1
```

Asterisk's echo hangs up on `#`, so the held call sends digits without it.

A call between the two users: start the answering side as `1002`, then call it
from the `1001` shell.

```bash
SIPX_AOR=sip:1002@127.0.0.1 SIPX_PASSWORD=<LAB_PASSWORD_1002> \
  uv run python examples/answer.py

uv run python examples/call.py sip:1002@127.0.0.1

# or call 1002, then transfer it to the tone extension
uv run python examples/transfer.py sip:1002@127.0.0.1 sip:700@127.0.0.1
```

Asterisk accepts a transfer only of a bridged call, so transfer a call to
another user, not one to `600` or `700`.

The command line does the same basics, over UDP or TCP:

```bash
uv run sipx register --aor sip:1001@127.0.0.1
uv run sipx options sip:600@127.0.0.1 --aor sip:1001@127.0.0.1 --transport tcp
uv run sipx call sip:700@127.0.0.1 --aor sip:1001@127.0.0.1 --dtmf ,42# --trace
uv run sipx call sip:600@127.0.0.1 --aor sip:1001@127.0.0.1 --ladder
uv run sipx watch 1001 1002 --aor sip:1001@127.0.0.1
SIPX_PASSWORD=<LAB_PASSWORD_1002> \
  uv run sipx answer --aor sip:1002@127.0.0.1 --port 5090
```

Extension `700` reads the digits after its tone, so the comma in `,42#` waits
2 seconds before them.

## TLS

Asterisk makes a certificate for `localhost` each time the container is
created. Copy it out to trust it (git ignores the copy), and use `localhost`,
the name it is valid for:

```bash
docker compose cp asterisk:/etc/asterisk/tls/lab.crt lab.crt

uv run sipx register --aor sip:1001@localhost --transport tls --tls-ca lab.crt
uv run sipx call sips:600@localhost --aor sip:1001@localhost \
  --transport tls --tls-ca lab.crt --ladder
```

## Examples without a server

```bash
uv run python examples/loopback.py

uv run python examples/message.py listen 5062
uv run python examples/message.py send sip:bob@127.0.0.1:5062 "hello"
```

`examples/presence.py publish <uri> open` needs a server that accepts PUBLISH;
this lab's Asterisk is not set up for it.

## SIPp

Replace `<host-ip>` with this machine's address (`ip route get 1.1.1.1` shows
it after `src`).

SIPp answers, sipx calls:

```bash
docker compose run --rm --build sipp -sf uas.xml -i <host-ip> -mi <host-ip> \
  -p 5070 -rtp_echo -m 1

uv run python examples/call.py sip:uas@<host-ip>:5070
```

SIPp calls, sipx answers:

```bash
uv run python examples/answer.py 5062

docker compose run --rm --build sipp -sf uac.xml <host-ip>:5062 \
  -i <host-ip> -mi <host-ip> -p 5070 -s bob -m 1
```
