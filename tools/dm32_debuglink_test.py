# -*- coding: utf-8 -*-
"""
RadioFoundry 版 DM32 デバッグリンク 疎通テスト（AIOC 経由、読み取りのみ・送信しない）

使い方（Windows）:
    py -m pip install pyserial
    py dm32_debuglink_test.py --port COM5

内容:
    1. PING     (0x01) 送ったバイト列がそのまま返るか
    2. VERSION  (0x02) ファームウェア情報（board= など）
    3. GET_VIEW (0x09) section 0 (core) / 1 (channel) / 28 (board) の状態
    無線機の設定変更・PTT・送信は一切行わない。

根拠: RadioFoundry docs/spec/debuglink.md 2章（フレーム形式・CRC）、3章（コマンド表）
      docs/spec/hardware-dm32.md 3.1（K1 端子 UART0 115200 8N1）

注意: AIOC は DTR=1（かつ RTS=0）で PTT ON になる。本スクリプトはポートを開く前に
      DTR=0 / RTS=0 を設定する。念のため無線機の出力はダミーロード（または ATT 経由の
      測定器）につないだ状態で実行すること。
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
CMD_PING = 0x01
CMD_VERSION = 0x02
CMD_GET_VIEW = 0x09
STATUS = {0: "OK", 1: "unknown command", 2: "bad argument", 3: "busy", 4: "unavailable",
          5: "bad CRC", 6: "request too long", 7: "refused"}


def crc16_ccitt_false(data: bytes) -> int:
    """CRC-16/CCITT-FALSE: poly 0x1021, init 0xFFFF, 反転なし, 最終 XOR なし"""
    crc = 0xFFFF
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc


def build_frame(cmd: int, seq: int, payload: bytes = b"") -> bytes:
    body = struct.pack("<BBH", cmd, seq, len(payload)) + payload
    return SYNC + body + struct.pack("<H", crc16_ccitt_false(body))


def hexs(b: bytes, limit: int = 64) -> str:
    s = b[:limit].hex(" ")
    return s + (" ..." if len(b) > limit else "")


def read_reply(ser, seq: int, timeout: float = 1.5):
    """A5 5A を探して 1 フレーム読む。戻り値: (cmd, seq, payload, raw) または (None, None, None, raw)"""
    buf = b""
    t_end = time.time() + timeout
    while time.time() < t_end:
        chunk = ser.read(ser.in_waiting or 1)
        if chunk:
            buf += chunk
        i = buf.find(SYNC)
        if i >= 0 and len(buf) >= i + 6:
            cmd, rseq, length = struct.unpack("<BBH", buf[i + 2:i + 6])
            end = i + 6 + length + 2
            if len(buf) >= end:
                body = buf[i + 2:i + 6 + length]
                crc_rx = struct.unpack("<H", buf[i + 6 + length:end])[0]
                if crc_rx != crc16_ccitt_false(body):
                    print(f"  CRC 不一致: 受信 {crc_rx:04X} / 計算 {crc16_ccitt_false(body):04X}")
                    return None, None, None, buf
                return cmd, rseq, buf[i + 6:i + 6 + length], buf
    return None, None, None, buf


def transact(ser, cmd: int, seq: int, payload: bytes = b"", label: str = ""):
    frame = build_frame(cmd, seq, payload)
    ser.reset_input_buffer()
    print(f"\n=== {label} ===")
    print(f"  送信 {len(frame)}B: {hexs(frame)}")
    ser.write(frame)
    ser.flush()
    rcmd, rseq, pl, raw = read_reply(ser, seq)
    if rcmd is None:
        print(f"  応答なし（受信 {len(raw)}B: {hexs(raw)}）")
        return None
    st = pl[0] if pl else None
    print(f"  受信 cmd=0x{rcmd:02X} seq={rseq} len={len(pl)} status={st} ({STATUS.get(st, '?')})")
    if rcmd == 0xFF:
        print("  エラーフレーム（要求を解読できなかった）")
        return None
    if rcmd != (cmd | 0x80) or rseq != seq:
        print(f"  期待と異なる応答（期待 cmd=0x{cmd | 0x80:02X} seq={seq}）")
    return pl


def main():
    ap = argparse.ArgumentParser(description="RadioFoundry DM32 debug link test via AIOC (read only)")
    ap.add_argument("--port", default="COM5")
    ap.add_argument("--baud", type=int, default=115200)
    args = ap.parse_args()

    # 自己確認: CRC-16/CCITT-FALSE の check 値（debuglink.md 2章）
    assert crc16_ccitt_false(b"123456789") == 0x29B1, "CRC 実装エラー"

    ser = serial.Serial()
    ser.port = args.port
    ser.baudrate = args.baud
    ser.bytesize = serial.EIGHTBITS
    ser.parity = serial.PARITY_NONE
    ser.stopbits = serial.STOPBITS_ONE
    ser.timeout = 0.05
    ser.dtr = False   # AIOC: DTR=1 で PTT ON。開く前に 0 にする
    ser.rts = False
    ser.open()
    print(f"{args.port} {args.baud} 8N1 を開きました（DTR={ser.dtr} RTS={ser.rts}）")
    time.sleep(0.3)
    stale = ser.read(ser.in_waiting or 0)
    if stale:
        print(f"接続直後の受信データ {len(stale)}B: {hexs(stale)}")

    ok = True
    try:
        # 1. PING
        msg = b"AIOC-PING-123"
        pl = transact(ser, CMD_PING, 1, msg, "PING")
        if pl is None or pl[0] != 0 or pl[1:] != msg:
            ok = False
            print("  → PING 失敗")
        else:
            print("  → PING 成功（送ったバイト列が返った）")

        # 2. VERSION
        pl = transact(ser, CMD_VERSION, 2, b"", "VERSION")
        if pl and pl[0] == 0:
            print(pl[1:].decode("ascii", "replace"))
        else:
            ok = False

        # 3. GET_VIEW: core(0) / channel(1) / board(28)
        for seq, sec in ((3, 0), (4, 1), (5, 28)):
            pl = transact(ser, CMD_GET_VIEW, seq, bytes([sec]), f"GET_VIEW section {sec}")
            if pl and pl[0] == 0 and len(pl) >= 6:
                ms, nxt = struct.unpack("<IB", pl[1:6])
                print(f"  ms={ms} next={nxt}")
                print(pl[6:].decode("ascii", "replace"))
            else:
                ok = False
            time.sleep(0.05)
    finally:
        ser.dtr = False
        ser.rts = False
        ser.close()

    print("\n結果:", "全項目 応答あり" if ok else "応答のない項目あり（上のログを共有してください）")


if __name__ == "__main__":
    main()
