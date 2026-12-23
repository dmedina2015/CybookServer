#!/usr/bin/env python3
"""Run a command on the Cybook through the USB serial console (/dev/cu.usbmodem101)."""
import os, sys, time, select, termios, tty, secrets

PORT = os.environ.get("CYBOOK_USB", "/dev/cu.usbmodem101")
cmd = " ".join(sys.argv[1:]) if len(sys.argv) > 1 else sys.stdin.read()
timeout = float(os.environ.get("USB_TIMEOUT", "20"))

fd = os.open(PORT, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
try:
    tty.setraw(fd)
    attrs = termios.tcgetattr(fd)
    attrs[4] = termios.B115200
    attrs[5] = termios.B115200
    termios.tcsetattr(fd, termios.TCSANOW, attrs)
except Exception:
    pass

def drain(seconds=0.2):
    end = time.time() + seconds
    while time.time() < end:
        r, _, _ = select.select([fd], [], [], 0.05)
        if r:
            try:
                os.read(fd, 65536)
            except Exception:
                pass

# drain buffer and disable echo so markers do not show up in the echo
drain(0.3)
os.write(fd, b"\n")
drain(0.3)
os.write(fd, b"stty -echo 2>/dev/null\n")
time.sleep(0.3)
drain(0.2)

tok = secrets.token_hex(4)
begin = f"__B_{tok}__"
end = f"__E_{tok}__"
wrapped = f"echo {begin}; {cmd}; echo {end}\n"
os.write(fd, wrapped.encode())

buf = b""
deadline = time.time() + timeout
while time.time() < deadline:
    r, _, _ = select.select([fd], [], [], 0.25)
    if not r:
        continue
    try:
        d = os.read(fd, 65536)
    except BlockingIOError:
        continue
    if not d:
        continue
    buf += d
    if end.encode() in buf:
        # grab any immediate remainder
        drain(0.2)
        break
# re-enable echo and close
try:
    os.write(fd, b"stty echo 2>/dev/null\n")
except Exception:
    pass
time.sleep(0.1)
os.close(fd)

text = buf.decode("utf-8", "replace").replace("\r", "")
out = text
if begin in out:
    out = out.split(begin, 1)[1]
if end in out:
    out = out.split(end, 1)[0]
lines = out.split("\n")
while lines and lines[0].strip() == "":
    lines.pop(0)
while lines and lines[-1].strip() == "":
    lines.pop()
print("\n".join(lines).strip())
if end not in text:
    print("\n[timeout waiting for final marker]", file=sys.stderr)
    sys.exit(124)
