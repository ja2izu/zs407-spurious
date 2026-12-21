# -*- coding: utf-8 -*-
r"""
tinySA Ultra+ (ZS407) 実機確認スクリプト（入力には何もつながない／無線機は送信しない）

使い方（PowerShell）:
    py -m pip install pyserial
    py "$env:USERPROFILE\Downloads\zs407_check.py"              ← COM ポート一覧を表示
    py "$env:USERPROFILE\Downloads\zs407_check.py" --port COM6  ← 確認を実行

確認内容:
    1. version / info の応答（機種判別用の文字列）
    2. rbw 1 / 10 / 100 / 850、attenuate auto がエラーにならないか
    3. scan 144000000 146000000 11 3 の出力形式（1行1点「周波数 値」か）
    4. scan 450 点の所要時間（RBW 1 / 10 / 100 / 850kHz）と、測定全体の推定時間
    5. capture のバイト数（480x320x2 = 307200 か）。生データを保存し、Pillow があれば PNG も保存

結果はコンソールに表示し、同じ内容を zs407_check_<日時>.txt に保存する（スクリプトと同じフォルダ）。
アプリ（spurious_measure.html）と同じ点数・RBW 区分で推定する（v0.2.0 の PRESETS と同じ値）。
"""
import argparse
import datetime
import math
import os
import sys
import time

try:
    import serial
    import serial.tools.list_ports
except ImportError:
    print("pyserial がありません:  py -m pip install pyserial")
    sys.exit(1)

PROMPT = b"ch> "
LOG_LINES = []


def out(s=""):
    print(s)
    LOG_LINES.append(s)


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
        """cmd を送り、プロンプトまで受信。エコー行とプロンプトを除いたバイト列と所要秒を返す"""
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
        return b.decode("ascii", "replace"), dt


def parse_scan(txt):
    rows = []
    for line in txt.splitlines():
        p = line.split()
        if len(p) >= 2:
            try:
                rows.append((float(p[0]), float(p[1])))
            except ValueError:
                pass
    return rows


def _isnum(a, b):
    try:
        float(a)
        float(b)
        return True
    except ValueError:
        return False


# アプリ v0.2.0 の PRESETS と同じ区分
PLAN = {
    "144MHz": [("帯域外", 1, 401, None),
               ("100k-150kHz", 1, 51, 1e3), ("150kHz-30MHz", 10, 2986, 10e3),
               ("30MHz-1GHz", 100, 9701, 100e3), ("1GHz-1.5GHz", 850, 590, 850e3)],
    "430MHz": [("帯域外", 1, 301, None),
               ("30MHz-1GHz", 100, 9701, 100e3), ("1GHz-3GHz", 850, 2354, 850e3)],
}
# RBW ごとの 450 点テストの開始周波数（測定で使う範囲の中）
TEST_START = {1: 144.9e6, 10: 150e3, 100: 30e6, 850: 1e9}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port")
    ap.add_argument("--no-capture", action="store_true")
    args = ap.parse_args()

    if not args.port:
        print("COM ポート一覧:")
        for p in serial.tools.list_ports.comports():
            vid = f"{p.vid:04X}" if p.vid is not None else "----"
            pid = f"{p.pid:04X}" if p.pid is not None else "----"
            print(f"  {p.device:8s} VID={vid} PID={pid} {p.description}")
        print("ZS407 のポートを --port で指定してください（tinySA は VID=0483 PID=5740、FW v1.4-354 の ZS405 は VID=1781 PID=0A44、AIOC は VID=1209）")
        return

    here = os.path.dirname(os.path.abspath(__file__))
    stamp = datetime.datetime.now().strftime("%y%m%d%H%M")
    out(f"zs407_check {datetime.datetime.now().isoformat(timespec='seconds')} port={args.port}")
    for p in serial.tools.list_ports.comports():
        if p.device.upper() == args.port.upper():
            out(f"USB: VID={p.vid:04X} PID={p.pid:04X} {p.description}" if p.vid is not None else f"USB: {p.description}")
    sa = TinySA(args.port)
    try:
        out("\n=== 1. version / info ===")
        for c in ("version", "info"):
            t, _ = sa.text(c)
            out(f"--- {c} ---")
            out(t.rstrip())

        out("\n=== 2. 設定コマンド ===")
        for c in ("attenuate auto", "rbw 1", "rbw 10", "rbw 100", "rbw 850"):
            t, dt = sa.text(c)
            out(f"{c:16s} 応答={t.strip()!r} ({dt * 1000:.0f}ms)")

        out("\n=== 3. scan 出力形式 ===")
        sa.text("rbw 100")
        t, dt = sa.text("scan 144000000 146000000 11 3", 30)
        rows = parse_scan(t)
        out(f"点数 {len(rows)}（期待 11）所要 {dt:.2f}s")
        out("先頭3行（そのまま）:")
        for line in t.splitlines()[:3]:
            out("  " + repr(line))

        out("\n=== 4. scan 450 点の所要時間 ===")
        perpt = {}
        for rbw in (1, 10, 100, 850):
            step = rbw * 1e3
            s0 = TEST_START[rbw]
            s1 = s0 + 449 * step
            sa.text(f"rbw {rbw}")
            t, dt = sa.text(f"scan {int(s0)} {int(s1)} 450 3", 600)
            rows = parse_scan(t)
            n = len(rows)
            perpt[rbw] = dt / max(n, 1)
            out(f"RBW {rbw:>3}kHz {s0 / 1e6:.3f}-{s1 / 1e6:.3f}MHz: {n}点 {dt:.2f}s（{perpt[rbw] * 1000:.2f}ms/点）")
            if rows:
                lv = sorted(r[1] for r in rows)
                out(f"    レベル 最小 {lv[0]:.1f} / 中央値 {lv[len(lv) // 2]:.1f} / 最大 {lv[-1]:.1f} dBm（ZS407 入力端での値）")
            raw_scan = os.path.join(here, f"zs407_scan_{stamp}_rbw{rbw}.txt")
            with open(raw_scan, "w", encoding="utf-8", newline="") as f:
                f.write(t)
            bad = [ln for ln in t.splitlines() if ln.strip() and len(ln.split()) < 2]
            bad += [ln for ln in t.splitlines() if len(ln.split()) >= 2 and not _isnum(ln.split()[0], ln.split()[1])]
            lines = [ln for ln in t.splitlines() if ln.strip()]
            out(f"    受信行数 {len(lines)} / 数値として読めない行 {len(bad)}（生データ: {os.path.basename(raw_scan)}）")
            for ln in bad[:5]:
                out("      " + repr(ln))

        out("\n=== 推定（アプリ v0.2.0 の区分、キャプチャ除く）===")
        for band, plan in PLAN.items():
            total = 0.0
            for name, rbw, pts, _ in plan:
                est = perpt[rbw] * pts
                total += est
                out(f"{band} {name:14s} RBW {rbw:>3}kHz {pts:>5}点 {math.ceil(pts / 450):>2}回 推定 {est:7.1f}s")
            out(f"{band} 合計 推定 {total:.1f}s（{total / 60:.1f}分）")

        if not args.no_capture:
            out("\n=== 5. capture ===")
            need = 480 * 320 * 2
            b, dt = sa.cmd_bytes("capture", 30, need - 1)
            out(f"受信 {len(b)}B（期待 {need}B）所要 {dt:.2f}s")
            raw_path = os.path.join(here, f"zs407_capture_{stamp}.bin")
            with open(raw_path, "wb") as f:
                f.write(b)
            out(f"生データ保存: {raw_path}")
            try:
                from PIL import Image
                for order in ("BE", "LE"):
                    img = Image.new("RGB", (480, 320))
                    px = img.load()
                    for y in range(320):
                        for x in range(480):
                            i = (y * 480 + x) * 2
                            if i + 1 >= len(b):
                                continue
                            v = (b[i] << 8 | b[i + 1]) if order == "BE" else (b[i + 1] << 8 | b[i])
                            r, g, bl = (v >> 11) & 31, (v >> 5) & 63, v & 31
                            px[x, y] = (r << 3 | r >> 2, g << 2 | g >> 4, bl << 3 | bl >> 2)
                    pth = os.path.join(here, f"zs407_capture_{stamp}_{order}.png")
                    img.save(pth)
                    out(f"PNG 保存（{order}）: {pth}")
                out("BE / LE のうち、色が正しい方を教えてください")
            except ImportError:
                out("Pillow がないため PNG は作りません（py -m pip install pillow で作れます）")
    except Exception as e:
        out(f"\nエラー: {e}")
    finally:
        sa.close()
        log_path = os.path.join(here, f"zs407_check_{stamp}.txt")
        with open(log_path, "w", encoding="utf-8") as f:
            f.write("\n".join(LOG_LINES) + "\n")
        print(f"\nログ保存: {log_path}")


if __name__ == "__main__":
    main()
