# -*- coding: utf-8 -*-
r"""
ZS407 画面写真テスト（fc を画面の点に乗せる + waitscan + marker peak 方式）

使い方（PowerShell）:
    py -m pip install pyserial
    py "$env:USERPROFILE\Downloads\zs407_screen_test.py"                                   ← COM ポート一覧を表示
    py "$env:USERPROFILE\Downloads\zs407_screen_test.py" --port COM12 --band 430            ← 手動 PTT
    py "$env:USERPROFILE\Downloads\zs407_screen_test.py" --port COM12 --band 430 --aioc COM5  ← AIOC の DTR で PTT（D168UV など）

    主なオプション:
        --band 144|430   144: 広帯域 100kHz〜1.5GHz、430: 30MHz〜3GHz（アプリの capture 範囲）を基準に、fc が点に乗るよう少し広げる
        --fc 435.000     搬送波周波数 [MHz]（既定 144 帯 145.000、430 帯 435.000）
        --rbw 300        広帯域の RBW [kHz]（アプリ v0.5.6 既定 = 1GHz超オプション ON の 300）
        --att 25         内蔵アッテネータ [dB]（アプリ既定 25）
        --limit -60      参考表示用の基準 [dBc]（判定はしない。画面データで基準を超える点を一覧表示するだけ）

各画面（広帯域、搬送波付近 fc±約1MHz・RBW 10kHz）で行うこと（tinySA FW v1.4-354 のソースで確認したコマンド）:
    rbw → sweep 開始 終了 450 → waitscan 1（1回最後まで掃引して停止）→ marker 1 peak（最大値にマーカー）
    → 0.5 秒待つ → capture（PNG）→ data 2 と frequencies（画面と同じ掃引のデータを CSV に）
    最後に resume で連続掃引に戻す。
    PTT ON の後、まず fc±100kHz を scan して搬送波を確認し（3 回まで）、見えなければ中止する（--min-carrier、既定 -40dBm）。
    広帯域の前に、同じ RBW で fc±5MHz の画面（diag）も撮る（広帯域で搬送波が見えない原因の切り分け用）。
    各画面のデータ（frequencies / data 2）は capture より先に読む。
    capture のデータ長が合わないときは同じ画面を 1 回取り直し、生データを scr_<日時>_<画面>_capture_tryN.bin に保存する。

出力（スクリプトと同じフォルダ）:
    scr_<日時>_wide.png / scr_<日時>_wide.csv、scr_<日時>_carrier.png / scr_<日時>_carrier.csv、scr_<日時>_log.txt
    CSV は「周波数Hz, 画面データdBm（tinySA 入力端の値、外部ATT補正なし）」。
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
POINTS = 450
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

    def capture_raw(self, timeout=30.0, idle=2.0):
        """capture を送り、プロンプトで終わった時点か、受信が idle 秒途切れた時点で打ち切る。
        戻り値：(エコー行とプロンプトを除いたバイト列, 所要秒, プロンプトで終わったか)"""
        self.s.reset_input_buffer()
        t0 = time.perf_counter()
        self.s.write(b"capture\r")
        need = W * H * 2
        buf = bytearray()
        t_end = time.time() + timeout
        last = time.time()
        while time.time() < t_end:
            chunk = self.s.read(self.s.in_waiting or 1)
            if chunk:
                buf += chunk
                last = time.time()
                if buf.endswith(PROMPT) and len(buf) >= need + 9:
                    break
            elif buf and time.time() - last > idle:
                break
        dt = time.perf_counter() - t0
        data = bytes(buf)
        start = 0
        i = data.find(b"capture", 0, 256)
        if i >= 0:
            j = data.find(b"\n", i)
            start = j + 1 if j >= 0 else len(data)
        ended = data.endswith(PROMPT)
        end = len(data) - len(PROMPT) if ended else len(data)
        return data[start:end], dt, ended

    def capture(self, debug_path=None, tries=2):
        """画面は waitscan 後で停止しているため、不足時は同じ画面をもう一度取り直す"""
        need = W * H * 2
        for n in range(1, tries + 1):
            b, dt, ended = self.capture_raw()
            if len(b) == need:
                return b, dt
            out(f"  capture {n}回目: 受信 {len(b)}B / 期待 {need}B（差 {len(b) - need}B、プロンプト{'あり' if ended else 'なし'}、{dt:.1f}s）")
            if debug_path:
                with open(f"{debug_path}_try{n}.bin", "wb") as f:
                    f.write(b)
                out(f"    生データ保存 → {os.path.basename(debug_path)}_try{n}.bin（末尾 16B: {b[-16:].hex()}）")
            time.sleep(0.5)
        raise RuntimeError("capture のデータ長が合わないため PNG を作りません")


def save_png(path, rgb565_be):
    """RGB565（ビッグエンディアン）を PNG に保存（標準ライブラリのみ）"""
    rows = bytearray()
    for y in range(H):
        rows.append(0)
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


def wide_grid(fc, s0, e0, n=POINTS):
    """fc がちょうど点に乗る開始・終了を求める。間隔は整数Hz（FW の set_frequencies は span/(n-1) の余りを配分するため、
    span が (n-1) の倍数なら誤差なし）。終了は e0 以上（少し広がる）。開始は s0 付近"""
    st0 = (e0 - s0) / (n - 1)
    k = max(1, int((fc - s0) // st0))    # 切り捨て：間隔が st0 以上になり、終了が e0 以上になる
    step = int((fc - s0) // k)
    while (fc - k * step) + (n - 1) * step < e0:   # 整数化で終了が e0 に届かない場合だけ 1Hz ずつ広げる
        step += 1
    start = int(fc - k * step)
    return start, start + (n - 1) * step, step, k


def near_grid(fc, half_span, n=POINTS):
    """fc±half_span 付近で fc が点 (n/2 - 1) に乗る開始・終了"""
    step = int(2 * half_span // (n - 1))
    k = n // 2 - 1
    start = int(fc - k * step)
    return start, start + (n - 1) * step, step, k


def parse_lines_float(txt):
    v = []
    for ln in txt.splitlines():
        ln = ln.strip()
        if not ln:
            continue
        try:
            v.append(float(ln.split()[0]))
        except ValueError:
            pass
    return v


def carrier_present(sa, fc, min_dbm):
    """送信確認：fc±100kHz を RBW 10kHz・41 点で scan し、最大値が min_dbm 以上か（アプリ v0.5.1 の搬送波確認と同じ範囲・RBW）"""
    sa.text("rbw 10")
    t, dt = sa.text(f"scan {int(fc - 100e3)} {int(fc + 100e3)} 41 3", 60)
    best = None
    for ln in t.splitlines():
        p = ln.split()
        if len(p) >= 2:
            try:
                f_, v = float(p[0]), float(p[1])
            except ValueError:
                continue
            if best is None or v > best[1]:
                best = (f_, v)
    if best is None:
        out(f"  送信確認：scan の応答を読めません（{dt:.1f}s）")
        return False
    out(f"  送信確認：最大 {best[1]:.2f} dBm @ {best[0] / 1e6:.6f} MHz（基準 {min_dbm:g} dBm 以上、{dt:.1f}s）")
    return best[1] >= min_dbm


def shot(sa, label, rbw_khz, start, stop, step, k, fc, here, stamp, limit_dbc, excl_pts):
    out(f"[{label}] rbw {rbw_khz:g}kHz 開始 {start} Hz 終了 {stop} Hz 間隔 {step} Hz（fc は {k} 番目の点、0 始まり）")
    sa.text(f"rbw {rbw_khz:g}")
    sa.text(f"sweep {start} {stop} {POINTS}")
    r, _ = sa.text("sweep")
    out(f"  sweep 設定の読み返し: {r!r}")
    r, dt = sa.text("waitscan 1", 180)
    out(f"  waitscan 1: {dt:.2f}s（応答 {r!r}）")
    r, _ = sa.text("status")
    out(f"  status: {r!r}（Paused なら掃引停止中）")

    # 画面と同じ掃引のデータ（capture より先に読む。capture が失敗してもデータは残す）
    ftxt, _ = sa.text("frequencies", 10)
    dtxt, _ = sa.text("data 2", 10)
    freqs = parse_lines_float(ftxt)
    vals = parse_lines_float(dtxt)
    out(f"  frequencies {len(freqs)} 点 / data 2 {len(vals)} 点（期待 {POINTS}）")
    csv = f"scr_{stamp}_{label}.csv"
    with open(os.path.join(here, csv), "w", encoding="utf-8", newline="") as f:
        f.write("freq_Hz,level_dBm_raw\r\n")
        for i in range(min(len(freqs), len(vals))):
            f.write(f"{int(freqs[i])},{vals[i]:.2f}\r\n")
    out(f"  画面データ保存 → {csv}")
    if len(freqs) == len(vals) == POINTS:
        out(f"  点 {k} の周波数 {int(freqs[k])} Hz（fc {int(fc)} Hz、差 {int(freqs[k]) - int(fc)} Hz）")
        near = ", ".join(f"{i}:{freqs[i] / 1e6:.6f}MHz {vals[i]:.1f}dBm" for i in range(max(0, k - 3), min(POINTS, k + 4)))
        out(f"  点 {k}±3 の値: {near}")
        i_max = max(range(POINTS), key=lambda i: vals[i])
        ref = vals[i_max]
        out(f"  最大 {vals[i_max]:.2f} dBm @ {freqs[i_max] / 1e6:.6f} MHz（点 {i_max}）")
        over = [(freqs[i], vals[i] - ref) for i in range(POINTS)
                if abs(i - i_max) > excl_pts and vals[i] - ref > limit_dbc]
        out(f"  参考：最大点±{excl_pts}点を除き {limit_dbc:g}dBc を超える点 {len(over)} 個（判定ではありません）")
        for f_, d in sorted(over, key=lambda x: -x[1])[:10]:
            out(f"    {f_ / 1e6:.6f} MHz {d:.1f} dBc")

    r, _ = sa.text("marker 1 peak")
    out(f"  marker 1 peak: {r!r}（番号 点 周波数Hz 値）")
    try:
        mk = r.split()
        if int(mk[1]) != k:
            out(f"  注意：マーカーが搬送波の点 {k} ではなく点 {mk[1]}（{int(mk[2]) / 1e6:.6f}MHz）にあります")
    except (IndexError, ValueError):
        out("  注意：marker の応答を読めません")
    time.sleep(0.5)
    try:
        data, dt = sa.capture(os.path.join(here, f"scr_{stamp}_{label}_capture"))
        png = f"scr_{stamp}_{label}.png"
        save_png(os.path.join(here, png), data)
        out(f"  capture {dt:.1f}s → {png}")
    except Exception as e:
        out(f"  capture 失敗: {e}（次の画面に進みます）")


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
    ap.add_argument("--limit", type=float, default=-60)
    ap.add_argument("--min-carrier", type=float, default=-40, help="送信確認の最小レベル [dBm]（tinySA 入力端）")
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

    s0, e0 = (100e3, 1.5e9) if args.band == "144" else (30e6, 3e9)
    fc_mhz = args.fc if args.fc else (145.000 if args.band == "144" else 435.000)
    fc = int(round(fc_mhz * 1e6))
    wg = wide_grid(fc, s0, e0)
    ng = near_grid(fc, 1e6)

    here = os.path.dirname(os.path.abspath(__file__))
    stamp = datetime.datetime.now().strftime("%y%m%d%H%M")
    out(f"zs407_screen_test port={args.port} band={args.band} fc={fc_mhz:.6f}MHz rbw={args.rbw:g}kHz att={args.att}dB aioc={args.aioc or 'なし（手動）'}")

    sa = TinySA(args.port)
    ptt = None
    t_tx = None
    try:
        ptt = Ptt(args.aioc)
        v, _ = sa.text("version")
        out(f"version: {v}")
        r, _ = sa.text(f"attenuate {args.att}")
        out(f"attenuate {args.att} → 応答 {r!r}")

        ptt.on()
        t_tx = time.perf_counter()
        ok = False
        for n in range(3):
            if carrier_present(sa, fc, args.min_carrier):
                ok = True
                break
            time.sleep(1.0)
        if not ok:
            # 搬送波がどこにも出ていないのか、周波数がずれているのかを見る（RBW 100kHz、fc±15MHz、301 点）
            sa.text("rbw 100")
            t, dt = sa.text(f"scan {int(fc - 15e6)} {int(fc + 15e6)} 301 3", 60)
            rows = []
            for ln in t.splitlines():
                p_ = ln.split()
                if len(p_) >= 2:
                    try:
                        rows.append((float(p_[0]), float(p_[1])))
                    except ValueError:
                        pass
            if rows:
                top = sorted(rows, key=lambda r: -r[1])[:3]
                out("  周辺の探索（fc±15MHz、RBW 100kHz）上位: " + ", ".join(f"{f_ / 1e6:.3f}MHz {v:.1f}dBm" for f_, v in top))
            raise RuntimeError("搬送波が見えません。送信されていない（PTT が入っていない、周波数が違う、ケーブル）可能性があるため中止します")
        # 診断用：広帯域と同じ RBW で fc±5MHz（間隔 約22kHz）。広帯域で搬送波が見えないときに、画面掃引で搬送波がどこに出るかを見る
        shot(sa, "diag", args.rbw, *near_grid(fc, 5e6), fc, here, stamp, args.limit, 20)
        shot(sa, "wide", args.rbw, *wg, fc, here, stamp, args.limit, 2)
        shot(sa, "carrier", 10, *ng, fc, here, stamp, args.limit, 20)
    except Exception as e:
        out(f"エラー: {e}")
    finally:
        if ptt:
            ptt.off()
            ptt.close()
        if t_tx is not None:
            out(f"送信時間 約 {time.perf_counter() - t_tx:.1f}s")
        try:
            r, _ = sa.text("resume")
            out("resume（連続掃引に戻す）")
        except Exception as e:
            out(f"resume 失敗: {e}")
        sa.close()
        log_path = os.path.join(here, f"scr_{stamp}_log.txt")
        with open(log_path, "w", encoding="utf-8") as f:
            f.write("\n".join(LOG_LINES) + "\n")
        print(f"ログ保存: {log_path}")


if __name__ == "__main__":
    main()
