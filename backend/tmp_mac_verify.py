"""Verifica los comandos de MAC (FDB) contra Huawei y ZTE."""
import sys

from src.database import SessionLocal
from src.models.olt import Olt
from src.olt.transport import SshTransport, TelnetTransport
from src.utils.crypto import decrypt_secret


def main(argv=None):
    db = SessionLocal()
    try:
        # Huawei MA5800-X2 (OLT #3): ONT en 0/1/0, ONT-ID 1
        h = db.get(Olt, 3)
        print("===== HUAWEI display mac-address port 0/1/0 ont 1 =====", flush=True)
        t = SshTransport(
            host=h.host, username=h.ssh_username,
            password=decrypt_secret(h.ssh_password_enc),
            port=h.ssh_port, timeout=20, command_terminator="\r\n",
        )
        if t.connect():
            t.send_command("enable")
            print(t.send_command("display mac-address port 0/1/0 ont 1"), flush=True)
            t.close()

        # ZTE C600 (OLT #2)
        z = db.get(Olt, 2)
        print("\n===== ZTE show gpon onu by sn HWTCDCA898B1 =====", flush=True)
        tz = TelnetTransport(
            host=z.host, username=z.telnet_username,
            password=decrypt_secret(z.telnet_password_enc),
            port=z.telnet_port, timeout=20,
        )
        if tz.connect():
            loc_out = tz.send_command("show gpon onu by sn HWTCDCA898B1")
            print(loc_out, flush=True)
            # la ubicación suele ser gpon-onu_1/1/8:5
            for line in loc_out.splitlines():
                if "gpon-onu_" in line:
                    loc = line.strip()
                    print(f"\n===== ZTE show mac gpon onu {loc} =====", flush=True)
                    print(tz.send_command(f"show mac gpon onu {loc}"), flush=True)
                    break
            tz.close()
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
