# -*- coding: utf-8 -*-
"""
RadioFoundry 版 DM32 デバッグリンク 設定テスト（AIOC 経由、送信しない）

周波数・FM・出力を PC から設定し、GET_VIEW で読み戻して確認する。PTT は使わない。

使い方（Windows）:
    py dm32_debuglink_set_test.py --port COM5 --freq 145.000
    py dm32_debuglink_set_test.py --port COM5 --freq 435.000
    オプション:
      --power max      最大出力（既定）。--power 0〜(段数-1) で段を指定
      --bw keep        バンド幅を変えない（既定）。narrow=12.5kHz / wide=25kHz

手順（debuglink.md 3.8 RADIO の op 番号）:
    1. GET_VIEW core で状態確認（state=idle でなければ中止）
    2. VFO でなければ op4（VFO on）
    3. op5（VFO 周波数、simplex）
    4. op31（mode 0 = FM、色コード・タイムスロットは変更なし）
    5. （--bw 指定時）op9（0 = 12.5kHz、1 = 25kHz）
    6. op7（出力を 1 段ずつ上げ下げ）で目標の段へ
    7. GET_VIEW core / channel で読み戻し、結果を表示

注意: 無線機の VFO の周波数・モード・出力が変わる（RadioFoundry の VFO 設定として保存される）。
      AIOC は DTR=1 で PTT ON になるため、開く前に DTR=0 / RTS=0 を設定する。
      念のため無線機はダミーロード（または ATT 経由の測定器）につないでおくこと。
"""
import argparse
import struct
import sys
import time

try:
    import serial
except ImportError:
    print("pyserial がありません:  py -m pip install pyserial")
    sys.exit(1)

SYNC = b"\xA5\x5A"
CMD_GET_VIEW = 0x09
CMD_RADIO = 0x0A
STATUS = {0: "OK", 1: "unknown command", 2: "bad argument", 3: "busy", 4: "unavailable",
          5: "bad CRC", 6: "request too long", 7: "refused"}


def crc16_ccitt_false(data: bytes) -> int:
    crc = 0xFFFF
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc


def build_frame(cmd: int, seq: int, payload: bytes = b"") -> bytes:
    body = struct.pack("<BBH", cmd, seq, len(payload)) + payload
    return SYNC + body + struct.pack("<H", crc16_ccitt_false(body))


def hexs(b: bytes, limit: int = 48) -> str:
    s = b[:limit].hex(" ")
    return s + (" ..." if len(b) > limit else "")


class Link:
    def __init__(self, port: str, baud: int):
        s = serial.Serial()
        s.port = port
        s.baudrate = baud
        s.bytesize = serial.EIGHTBITS
        s.parity = serial.PARITY_NONE
        s.stopbits = serial.STOPBITS_ONE
        s.timeout = 0.05
        s.dtr = False   # AIOC: DTR=1 で PTT ON。開く前に 0 にする
        s.rts = False
        s.open()
        self.s = s
        self.seq = 0
        time.sleep(0.3)
        self.s.read(self.s.in_waiting or 0)

    def close(self):
        self.s.dtr = False
        self.s.rts = False
        self.s.close()

    def request(self, cmd: int, payload: bytes = b"", timeout: float = 1.5, busy_retry: int = 20):
        """status と残りのペイロードを返す。busy(3) は 50ms 待って再送"""
        for _ in range(busy_retry + 1):
            self.seq = (self.seq + 1) & 0xFF
            frame = build_frame(cmd, self.seq, payload)
            self.s.reset_input_buffer()
            self.s.write(frame)
            self.s.flush()
            buf = b""
            t_end = time.time() + timeout
            got = None
            while time.time() < t_end and got is None:
                chunk = self.s.read(self.s.in_waiting or 1)
                if chunk:
                    buf += chunk
                i = buf.find(SYNC)
                if i >= 0 and len(buf) >= i + 6:
                    rcmd, rseq, length = struct.unpack("<BBH", buf[i + 2:i + 6])
                    end = i + 6 + length + 2
                    if len(buf) >= end:
                        body = buf[i + 2:i + 6 + length]
                        if struct.unpack("<H", buf[i + 6 + length:end])[0] != crc16_ccitt_false(body):
                            raise RuntimeError(f"CRC 不一致: {hexs(buf)}")
                        got = (rcmd, rseq, buf[i + 6:i + 6 + length])
            if got is None:
                raise RuntimeError(f"応答なし cmd=0x{cmd:02X} 送信={hexs(frame)} 受信={hexs(buf)}")
            rcmd, rseq, pl = got
            if rcmd == 0xFF:
                raise RuntimeError(f"エラーフレーム: {hexs(pl)}")
            if rcmd != (cmd | 0x80) or rseq != self.seq:
                raise RuntimeError(f"想定外の応答 cmd=0x{rcmd:02X} seq={rseq}（期待 0x{cmd | 0x80:02X} seq={self.seq}）")
            st = pl[0]
            if st == 3:
                time.sleep(0.05)
                continue
            return st, pl[1:]
        return 3, b""

    def view(self, section: int) -> dict:
        st, pl = self.request(CMD_GET_VIEW, bytes([section]))
        if st != 0:
            raise RuntimeError(f"GET_VIEW {section} 失敗 status={st} ({STATUS.get(st, '?')})")
        text = pl[5:].decode("ascii", "replace")
        out = {}
        for line in text.splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip()
        return out

    def radio(self, op: int, args: bytes, label: str):
        st, _ = self.request(CMD_RADIO, bytes([op]) + args)
        print(f"  RADIO op{op} {label}: status={st} ({STATUS.get(st, '?')})")
        if st != 0:
            raise RuntimeError(f"RADIO op{op} {label} が受け付けられませんでした")
        time.sleep(0.1)   # 要求は 20ms に 1 回まで。反映待ちを含め 100ms 空ける


def main():
    ap = argparse.ArgumentParser(description="RadioFoundry DM32 debug link set test via AIOC (no TX)")
    ap.add_argument("--port", default="COM5")
    ap.add_argument("--baud", type=int, default=115200)
    ap.add_argument("--freq", type=float, required=True, help="MHz（例 145.000 / 435.000）")
    ap.add_argument("--power", default="max", help="max または段番号（0 が最小）")
    ap.add_argument("--bw", default="keep", choices=["keep", "narrow", "wide"])
    args = ap.parse_args()
    assert crc16_ccitt_false(b"123456789") == 0x29B1

    hz = int(round(args.freq * 1e6))
    link = Link(args.port, args.baud)
    print(f"{args.port} {args.baud} 8N1 を開きました（DTR={link.s.dtr} RTS={link.s.rts}）")
    try:
        core = link.view(0)
        print(f"\n[変更前] state={core.get('state')} vfo={core.get('vfo')} tx_hz={core.get('tx_hz')} "
              f"mode={core.get('mode')} power={core.get('power')}({core.get('power_name')}) "
              f"power_names={core.get('power_names')} tot_s={core.get('tot_s')}")
        if core.get("state") != "idle":
            raise RuntimeError(f"state={core.get('state')}（idle ではないため中止）")

        print("\n[設定]")
        if core.get("vfo") != "1":
            link.radio(4, bytes([1]), "VFO on")
        link.radio(5, struct.pack("<I", hz), f"周波数 {hz} Hz")
        link.radio(31, bytes([0, 0xFF, 0]), "mode FM（cc・ts は変更なし）")
        if args.bw != "keep":
            link.radio(9, bytes([0 if args.bw == "narrow" else 1]), f"バンド幅 {args.bw}")

        core = link.view(0)
        count = int(core.get("power_count", "0"))
        target = count - 1 if args.power == "max" else int(args.power)
        if not (0 <= target < count):
            raise RuntimeError(f"出力の段 {target} は範囲外（0〜{count - 1}）")
        for _ in range(count * 2):
            cur = int(core.get("power", "-1"))
            if cur == target:
                break
            link.radio(7, struct.pack("<b", 1 if target > cur else -1), f"出力 {cur} → {'+1' if target > cur else '-1'}")
            core = link.view(0)
        ch = link.view(1)

        print(f"\n[変更後] state={core.get('state')} vfo={core.get('vfo')} rx_hz={core.get('rx_hz')} "
              f"tx_hz={core.get('tx_hz')} mode={core.get('mode')} bw={ch.get('ch.bw')} "
              f"power={core.get('power')}({core.get('power_name')}) tot_s={core.get('tot_s')}")
        ok = (core.get("tx_hz") == str(hz) and core.get("mode") == "fm"
              and int(core.get("power", "-1")) == target and core.get("vfo") == "1")
        print("\n結果:", "設定どおり（周波数・FM・出力）" if ok else "設定と読み戻しが一致しない項目あり（ログを共有してください）")
    except Exception as e:
        print("\nエラー:", e)
    finally:
        link.close()


if __name__ == "__main__":
    main()
