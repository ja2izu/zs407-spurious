# -*- coding: utf-8 -*-
r"""
ZS407 画面キャプチャの待ち時間テスト（v0.5.7 案の確認用。アプリ spurious_measure.html の画面キャプチャ部分だけを切り出したもの）

使い方（PowerShell）:
    py -m pip install pyserial
    py "$env:USERPROFILE\Downloads\zs407_capture_test.py"                                  ← COM ポート一覧を表示
    py "$env:USERPROFILE\Downloads\zs407_capture_test.py" --port COM12 --band 430           ← 手動 PTT
    py "$env:USERPROFILE\Downloads\zs407_capture_test.py" --port COM12 --band 430 --aioc COM5  ← AIOC の DTR で PTT（D168UV など）

    主なオプション:
        --band 144|430   144: 広帯域 100kHz〜1.5GHz、430: 30MHz〜3GHz（アプリの capture 範囲と同じ）
        --fc 435.000     搬送波付近キャプチャの中心周波数 [MHz]（既定 144 帯 145.000、430 帯 435.000）
        --rbw 300        広帯域キャプチャの RBW [kHz]（アプリ v0.5.6 既定 = 1GHz超オプション ON の 300。OFF なら 850）
        --att 25         内蔵アッテネータ [dB]（アプリ既定 25）
        --wide 5,10,15,20,25,30   広帯域で画面設定から何秒後にキャプチャするか
        --carrier 3,6,10          搬送波付近（fc±1MHz、RBW 10kHz）で何秒後にキャプチャするか

動作:
    1. version 表示、attenuate / rbw を設定
    2. PTT ON（手動なら Enter 待ち、--aioc なら DTR=1）
    3. 広帯域を sweep start/stop + resume で表示し、指定の各秒数でキャプチャ（アプリと同じコマンド）
    4. fc±1MHz・RBW 10kHz に切り替えて、指定の各秒数でキャプチャ
    5. PTT OFF（--aioc なら DTR=0。エラー時も必ず OFF）
    送信時間は既定値で約 45 秒（アプリの送信上限 90 秒以内）。

出力（スクリプトと同じフォルダ）:
    cap_<日時>_wide_<実経過秒>s.png、cap_<日時>_carrier_<実経過秒>s.png、cap_<日時>_log.txt
    PNG は RGB565 ビッグエンディアン（実機で確認済み）を変換したもの。Pillow 不要。
    何秒後の画像から線が最後まで描かれているかを見て、待ち時間を決めます。
"""
import argparse
import datetime
import os
import struct
import sys
import time
import zlib

try:
    import serial
    import serial.tools.list_ports
except ImportError:
    print("pyserial がありません:  py -m pip install pyserial")
    sys.exit(1)

PROMPT = b"ch> "
W, H = 480, 320
LOG_LINES = []


def out(s=""):
    line = f"{datetime.datetime.now().strftime('%H:%M:%S')} {s}"
    print(line)
    LOG_LINES.append(line)


class TinySA:
    def __init__(self, port):
        self.s = serial.Serial(port, 115200, timeout=0.05)
        time.sleep(0.3)
        self.s.reset_input_buffer()
        try:
            self.cmd_bytes("", 2.0)   # プロンプト同期
        except TimeoutError:
            pass

    def close(self):
        self.s.close()

    def cmd_bytes(self, cmd, timeout=10.0, min_payload=0):
        """cmd を送り、プロンプトまで受信。エコー行とプロンプトを除いたバイト列と所要秒を返す（zs407_check.py と同じ処理）"""
        self.s.reset_input_buffer()
        t0 = time.perf_counter()
        self.s.write((cmd + "\r").encode("ascii"))
        buf = bytearray()
        t_end = time.time() + timeout
        echo_len = len(cmd) + 2
        while time.time() < t_end:
            chunk = self.s.read(self.s.in_waiting or 1)
            if chunk:
                buf += chunk
                if buf.endswith(PROMPT) and len(buf) >= echo_len + min_payload:
                    break
        else:
            raise TimeoutError(f"タイムアウト: {cmd!r}（受信 {len(buf)}B）")
        dt = time.perf_counter() - t0
        data = bytes(buf)
        start = 0
        if cmd:
            i = data.find(cmd.encode("ascii"), 0, 256)
            if i >= 0:
                j = data.find(b"\n", i)
                start = j + 1 if j >= 0 else len(data)
        end = len(data) - len(PROMPT) if data.endswith(PROMPT) else len(data)
        return data[start:end], dt

    def text(self, cmd, timeout=10.0):
        b, dt = self.cmd_bytes(cmd, timeout)
        return b.decode("ascii", "replace").strip(), dt

    def set_sweep(self, start_hz, stop_hz):
        """アプリの setSweep と同じ：sweep start → sweep stop → resume"""
        self.text(f"sweep start {int(round(start_hz))}")
        self.text(f"sweep stop {int(round(stop_hz))}")
        self.text("resume")

    def capture(self):
        need = W * H * 2
        b, dt = self.cmd_bytes("capture", 30, need - 1)
        if len(b) < need - 1:
            raise RuntimeError(f"capture のデータ長不足（{len(b)} / {need}）")
        if len(b) < need:
            b = b + b"\x00" * (need - len(b))
        return b[:need], dt


def save_png(path, rgb565_be):
    """RGB565（ビッグエンディアン）を PNG に保存（標準ライブラリのみ）"""
    rows = bytearray()
    for y in range(H):
        rows.append(0)  # フィルタなし
        base = y * W * 2
        for x in range(W):
            i = base + x * 2
            v = (rgb565_be[i] << 8) | rgb565_be[i + 1]
            r, g, b = (v >> 11) & 31, (v >> 5) & 63, v & 31
            rows += bytes(((r << 3) | (r >> 2), (g << 2) | (g >> 4), (b << 3) | (b >> 2)))

    def chunk(tag, data):
        c = struct.pack(">I", len(data)) + tag + data
        return c + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    png = b"\x89PNG\r\n\x1a\n"
    png += chunk(b"IHDR", struct.pack(">IIBBBBB", W, H, 8, 2, 0, 0, 0))
    png += chunk(b"IDAT", zlib.compress(bytes(rows), 6))
    png += chunk(b"IEND", b"")
    with open(path, "wb") as f:
        f.write(png)


def parse_secs(s):
    v = sorted(float(x) for x in s.split(",") if x.strip())
    if not v:
        raise ValueError("秒数の指定が空です")
    return v


def capture_series(sa, label, secs, here, stamp):
    """画面設定直後を 0 秒として、指定秒数ごとにキャプチャ。実際の経過秒をファイル名に入れる"""
    t0 = time.perf_counter()
    for target in secs:
        wait = target - (time.perf_counter() - t0)
        if wait > 0:
            time.sleep(wait)
        t_cap = time.perf_counter() - t0
        data, dt = sa.capture()
        name = f"cap_{stamp}_{label}_{t_cap:05.1f}s.png"
        save_png(os.path.join(here, name), data)
        out(f"  {label}: 指定 {target:.0f}s → 実際 {t_cap:.1f}s にキャプチャ（転送 {dt:.1f}s）→ {name}")


class Ptt:
    def __init__(self, aioc_port):
        self.s = None
        if aioc_port:
            self.s = serial.Serial(aioc_port, 38400, timeout=0.1)
            self.s.dtr = False
            self.s.rts = False

    def on(self):
        if self.s:
            self.s.dtr = True
            out("PTT ON（AIOC DTR=1）")
            time.sleep(1.0)
        else:
            input("無線機の PTT を押して送信を始めてから Enter を押してください（以後、終了の表示まで押し続ける）: ")
            out("PTT ON（手動）")

    def off(self):
        if self.s:
            self.s.dtr = False
            out("PTT OFF（AIOC DTR=0）")
        else:
            out("PTT を離してください（送信停止）")

    def close(self):
        if self.s:
            try:
                self.s.dtr = False
            finally:
                self.s.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port")
    ap.add_argument("--band", choices=["144", "430"], default="430")
    ap.add_argument("--fc", type=float)
    ap.add_argument("--rbw", type=float, default=300)
    ap.add_argument("--att", type=int, default=25)
    ap.add_argument("--aioc")
    ap.add_argument("--wide", default="5,10,15,20,25,30")
    ap.add_argument("--carrier", default="3,6,10")
    args = ap.parse_args()

    if not args.port:
        print("COM ポート一覧:")
        for p in serial.tools.list_ports.comports():
            vid = f"{p.vid:04X}" if p.vid is not None else "----"
            pid = f"{p.pid:04X}" if p.pid is not None else "----"
            print(f"  {p.device:8s} VID={vid} PID={pid} {p.description}")
        print("tinySA のポートを --port で指定してください（VID=0483 PID=5740 または VID=1781 PID=0A44。AIOC は VID=1209）")
        return
    if not 0 <= args.att <= 30:
        print("--att は 0〜30 で指定してください")
        return

    wide_range = (100e3, 1.5e9) if args.band == "144" else (30e6, 3e9)
    fc_mhz = args.fc if args.fc else (145.000 if args.band == "144" else 435.000)
    fc = fc_mhz * 1e6
    wide_secs = parse_secs(args.wide)
    car_secs = parse_secs(args.carrier)

    here = os.path.dirname(os.path.abspath(__file__))
    stamp = datetime.datetime.now().strftime("%y%m%d%H%M")
    out(f"zs407_capture_test port={args.port} band={args.band} fc={fc_mhz:.3f}MHz rbw={args.rbw:g}kHz att={args.att}dB aioc={args.aioc or 'なし（手動）'}")
    out(f"広帯域 {wide_range[0] / 1e6:g}〜{wide_range[1] / 1e6:g}MHz キャプチャ {wide_secs} s / 搬送波付近 fc±1MHz RBW10kHz キャプチャ {car_secs} s")

    sa = TinySA(args.port)
    ptt = None
    t_tx = None
    try:
        ptt = Ptt(args.aioc)
        v, _ = sa.text("version")
        out(f"version: {v}")
        for c in (f"attenuate {args.att}", f"rbw {args.rbw:g}"):
            r, _ = sa.text(c)
            out(f"{c} → 応答 {r!r}")

        ptt.on()
        t_tx = time.perf_counter()

        out("広帯域の画面に切り替え（sweep start/stop + resume）")
        sa.set_sweep(*wide_range)
        capture_series(sa, "wide", wide_secs, here, stamp)

        out("搬送波付近の画面に切り替え（rbw 10、fc±1MHz）")
        sa.text("rbw 10")
        sa.set_sweep(fc - 1e6, fc + 1e6)
        capture_series(sa, "carrier", car_secs, here, stamp)
    except Exception as e:
        out(f"エラー: {e}")
    finally:
        if ptt:
            ptt.off()
            ptt.close()
        if t_tx is not None:
            out(f"送信時間 約 {time.perf_counter() - t_tx:.1f}s")
        sa.close()
        log_path = os.path.join(here, f"cap_{stamp}_log.txt")
        with open(log_path, "w", encoding="utf-8") as f:
            f.write("\n".join(LOG_LINES) + "\n")
        print(f"ログ保存: {log_path}")


if __name__ == "__main__":
    main()
