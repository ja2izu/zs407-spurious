# -*- coding: utf-8 -*-
r"""
ZS407 fc−625kHz 切り分けテスト（本物の発射か、測定器起因か）

使い方（PowerShell）:
    py -m pip install pyserial
    py "$env:USERPROFILE\Downloads\zs407_625_test.py"                                        ← COM ポート一覧を表示
    py "$env:USERPROFILE\Downloads\zs407_625_test.py" --port COM12 --aioc COM5                ← AIOC の DTR で PTT（D168UV など）
    py "$env:USERPROFILE\Downloads\zs407_625_test.py" --port COM12                            ← 手動 PTT

    主なオプション:
        --fc 145.000     搬送波周波数 [MHz]（既定 145.000）
        --offset -625    調べる位置 [kHz、fc からの差]（既定 -625）
        --atts 25,20,30  内蔵アッテネータ [dB] の組み合わせ（0〜30。先頭がアプリと同じ条件）
        --max-tx 85      送信時間の上限 [s]。超えそうなら残りの条件を飛ばして送信を止める

やること（tinySA FW v1.4-354 のソースで確認したコマンド：scan / rbw / attenuate / spur off|on|auto）:
    1. version と info を記録（FW 更新・キャリブレーション後のデータであることを残すため）
    2. PTT ON → fc±100kHz で搬送波を確認（3 回まで。見えなければ中止）
    3. 送信中に、条件ごとに
         a) 搬送波 fc±10kHz 21点（その条件での搬送波レベル。dBc の基準）
         b) fc−625kHz ±25kHz 101点（500Hz 間隔）
       条件の順番（重要なものから）:
         ATT 先頭値 × spur auto × RBW 10k / 3k（アプリと同じ条件）
         → 同じ ATT × spur off / on × RBW 10k / 3k
         → 残りの ATT × spur auto × RBW 10k / 3k
       加えて、搬送波の形の比較用に ATT 先頭値・spur auto で fc±25kHz 101点（RBW 10k / 3k）
    4. PTT OFF → 送信なしで fc−625kHz ±25kHz を ATT 先頭値・spur auto・RBW 10k / 3k で測る
    5. spur auto・attenuate 先頭値に戻し、resume

判定の目安（スクリプトは数値を並べるだけで、判定はしません）:
    本物の発射      ：−625k の山の幅が搬送波の幅と同じくらい（RBW に比例）で、dBc が条件によらずほぼ一定（±2dB 程度）
    測定器起因の疑い：山が搬送波より明らかに細い、ATT や spur の設定で dBc が大きく変わる、または消える

出力（スクリプトと同じフォルダ）:
    t625_<日時>_log.txt   ログと結果の一覧
    t625_<日時>.csv       全 scan の生データ（tinySA 入力端の値、外部ATT補正なし）
"""
import argparse
import datetime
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

    def cmd_bytes(self, cmd, timeout=10.0):
        """cmd を送り、プロンプトまで受信。エコー行とプロンプトを除いたバイト列と所要秒を返す（zs407_screen_test.py と同じ処理）"""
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
                if buf.endswith(PROMPT) and len(buf) >= echo_len:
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

    def scan(self, start, stop, points):
        """scan 開始 終了 点数 3（周波数と値）。戻り値：([(Hz, dBm)], 所要秒)"""
        t, dt = self.text(f"scan {int(start)} {int(stop)} {points} 3", 120)
        rows = []
        for ln in t.splitlines():
            p = ln.split()
            if len(p) >= 2:
                try:
                    rows.append((float(p[0]), float(p[1])))
                except ValueError:
                    pass
        return rows, dt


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
            input("無線機の PTT を押して送信を始めてから Enter を押してください（以後、PTT を離す表示まで押し続ける）: ")
            out("PTT ON（手動）")

    def off(self):
        if self.s:
            self.s.dtr = False
            out("PTT OFF（AIOC DTR=0）")
        else:
            input("PTT を離して送信を止めてから Enter を押してください: ")
            out("PTT OFF（手動）")

    def close(self):
        if self.s:
            try:
                self.s.dtr = False
            finally:
                self.s.close()


def peak(rows, f_lo, f_hi):
    c = [(i, f, v) for i, (f, v) in enumerate(rows) if f_lo <= f <= f_hi]
    if not c:
        return None
    return max(c, key=lambda x: x[2])


def width_at(rows, i_pk, drop_db):
    """ピーク点から左右に、ピークより drop_db 下がる位置までの幅 [Hz]（線形補間）。端まで下がらなければ None"""
    v_pk = rows[i_pk][1]
    th = v_pk - drop_db

    def side(direction):
        i = i_pk
        while 0 <= i + direction < len(rows):
            f0, v0 = rows[i]
            f1, v1 = rows[i + direction]
            if v1 <= th:
                if v0 == v1:
                    return f1
                return f0 + (f1 - f0) * (v0 - th) / (v0 - v1)
            i += direction
        return None

    lo, hi = side(-1), side(+1)
    if lo is None or hi is None:
        return None
    return hi - lo


def fmt_w(w):
    return "  ---  " if w is None else f"{w / 1e3:6.2f}k"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port")
    ap.add_argument("--aioc")
    ap.add_argument("--fc", type=float, default=145.000)
    ap.add_argument("--offset", type=float, default=-625.0)
    ap.add_argument("--atts", default="25,20,30")
    ap.add_argument("--max-tx", type=float, default=85.0)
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
    try:
        atts = [int(a) for a in args.atts.split(",") if a.strip()]
    except ValueError:
        print("--atts は 25,20,30 のように数字をカンマで区切って指定してください")
        return
    if not atts or any(not 0 <= a <= 30 for a in atts):
        print("--atts の値は 0〜30 で指定してください")
        return

    fc = int(round(args.fc * 1e6))
    ft = int(round(fc + args.offset * 1e3))      # 調べる位置（既定 fc−625kHz）
    a0 = atts[0]

    # 条件（重要なものから）。kind: spike = ft±25k、shape = 搬送波 fc±25k
    conds = []
    for spur in ("auto", "off", "on"):
        for rbw in (10, 3):
            conds.append((a0, spur, rbw, "spike"))
            if spur == "auto":
                conds.append((a0, spur, rbw, "shape"))
    for a in atts[1:]:
        for rbw in (10, 3):
            conds.append((a, "auto", rbw, "spike"))

    here = os.path.dirname(os.path.abspath(__file__))
    stamp = datetime.datetime.now().strftime("%y%m%d%H%M")
    out(f"zs407_625_test port={args.port} aioc={args.aioc or 'なし（手動）'} fc={args.fc:.6f}MHz 調べる位置 {ft / 1e6:.6f}MHz（fc{args.offset:+g}kHz） atts={atts} max-tx={args.max_tx:g}s")

    sa = TinySA(args.port)
    ptt = None
    t_tx = None
    raw = []        # (tx, att, spur, rbw, kind, f, v)
    results = []    # 条件ごとの結果
    try:
        ptt = Ptt(args.aioc)
        v, _ = sa.text("version")
        out(f"version: {v}")
        v, _ = sa.text("info", 10)
        out("info: " + " / ".join(x.strip() for x in v.splitlines() if x.strip()))

        cur = {"att": None, "spur": None, "rbw": None}

        def setup(att, spur, rbw):
            if cur["att"] != att:
                r, _ = sa.text(f"attenuate {att}")
                out(f"  attenuate {att}" + (f" → {r!r}" if r else ""))
                cur["att"] = att
            if cur["spur"] != spur:
                r, _ = sa.text(f"spur {spur}")
                out(f"  spur {spur}" + (f" → {r!r}" if r else ""))
                cur["spur"] = spur
            if cur["rbw"] != rbw:
                r, _ = sa.text(f"rbw {rbw}")
                out(f"  rbw {rbw}" + (f" → {r!r}" if r else ""))
                cur["rbw"] = rbw

        # --- 送信確認（アプリ v0.5.1 と同じ：RBW 10kHz、fc±100kHz、41点）---
        setup(a0, "auto", 10)
        ptt.on()
        t_tx = time.perf_counter()
        ok = False
        for n in range(3):
            rows, dt = sa.scan(fc - 100e3, fc + 100e3, 41)
            pk = peak(rows, fc - 100e3, fc + 100e3)
            if pk:
                out(f"送信確認 {n + 1}/3: 最大 {pk[2]:.2f} dBm @ {pk[1] / 1e6:.6f} MHz（基準 {args.min_carrier:g} dBm 以上、{dt:.1f}s）")
                if pk[2] >= args.min_carrier:
                    ok = True
                    break
            else:
                out(f"送信確認 {n + 1}/3: scan の応答を読めません")
            time.sleep(1.0)
        if not ok:
            raise RuntimeError("搬送波が見えません。送信されていない（PTT、周波数、ケーブル）可能性があるため中止します")

        # --- 送信中の測定 ---
        for att, spur, rbw, kind in conds:
            el = time.perf_counter() - t_tx
            if el > args.max_tx - 8:
                out(f"送信 {el:.1f}s：上限 {args.max_tx:g}s に近いため、残りの条件を飛ばします（ATT {att} spur {spur} RBW {rbw}k {kind} 以降）")
                break
            setup(att, spur, rbw)
            if kind == "shape":
                rows, dt = sa.scan(fc - 25e3, fc + 25e3, 101)
                for f, v in rows:
                    raw.append(("TX", att, spur, rbw, "carrier_shape", f, v))
                pk = peak(rows, fc - 5e3, fc + 5e3)
                if pk:
                    w3, w10 = width_at(rows, pk[0], 3), width_at(rows, pk[0], 10)
                    results.append(dict(tx="TX", att=att, spur=spur, rbw=rbw, kind="搬送波の形",
                                        f=pk[1], v=pk[2], dbc=None, w3=w3, w10=w10, n=len(rows), dt=dt))
                    out(f"[搬送波の形] ATT {att} spur {spur} RBW {rbw}k: {pk[2]:.2f} dBm @ {pk[1] / 1e6:.6f}MHz 幅 −3dB {fmt_w(w3)} −10dB {fmt_w(w10)}（{len(rows)}点 {dt:.1f}s）")
                continue
            # a) 搬送波レベル（この条件での dBc の基準）
            crow, dtc = sa.scan(fc - 10e3, fc + 10e3, 21)
            for f, v in crow:
                raw.append(("TX", att, spur, rbw, "carrier_ref", f, v))
            cpk = peak(crow, fc - 10e3, fc + 10e3)
            # b) fc−625kHz ±25kHz
            rows, dt = sa.scan(ft - 25e3, ft + 25e3, 101)
            for f, v in rows:
                raw.append(("TX", att, spur, rbw, "spike", f, v))
            pk = peak(rows, ft - 15e3, ft + 15e3)
            if not pk or not cpk:
                out(f"[fc{args.offset:+g}k] ATT {att} spur {spur} RBW {rbw}k: scan の応答を読めません（搬送波 {len(crow)}点 / 対象 {len(rows)}点）")
                continue
            vals = sorted(v for _, v in rows)
            floor = vals[len(vals) // 2]
            w3, w10 = width_at(rows, pk[0], 3), width_at(rows, pk[0], 10)
            dbc = pk[2] - cpk[2]
            results.append(dict(tx="TX", att=att, spur=spur, rbw=rbw, kind="対象",
                                f=pk[1], v=pk[2], dbc=dbc, w3=w3, w10=w10, n=len(rows), dt=dt + dtc,
                                carrier=cpk[2], floor=floor))
            out(f"[fc{args.offset:+g}k] ATT {att} spur {spur} RBW {rbw}k: 山 {pk[2]:.2f} dBm @ {(pk[1] - fc) / 1e3:+.1f}kHz "
                f"= {dbc:.1f} dBc（搬送波 {cpk[2]:.2f} dBm）、山−中央値 {pk[2] - floor:.1f}dB、幅 −3dB {fmt_w(w3)} −10dB {fmt_w(w10)}（{dt + dtc:.1f}s）")

        ptt.off()
        out(f"送信時間 約 {time.perf_counter() - t_tx:.1f}s")
        t_tx = None

        # --- 送信なし ---
        time.sleep(1.0)
        for rbw in (10, 3):
            setup(a0, "auto", rbw)
            rows, dt = sa.scan(ft - 25e3, ft + 25e3, 101)
            for f, v in rows:
                raw.append(("noTX", a0, "auto", rbw, "spike", f, v))
            pk = peak(rows, ft - 15e3, ft + 15e3)
            if pk:
                vals = sorted(v for _, v in rows)
                floor = vals[len(vals) // 2]
                results.append(dict(tx="noTX", att=a0, spur="auto", rbw=rbw, kind="対象",
                                    f=pk[1], v=pk[2], dbc=None, w3=None, w10=None, n=len(rows), dt=dt, floor=floor))
                out(f"[送信なし] ATT {a0} spur auto RBW {rbw}k: 最大 {pk[2]:.2f} dBm @ {pk[1] / 1e6:.6f}MHz、中央値 {floor:.2f} dBm（{dt:.1f}s）")
    except Exception as e:
        out(f"エラー: {e}")
    finally:
        if ptt:
            if t_tx is not None:
                try:
                    ptt.off()
                except Exception:
                    pass
                out(f"送信時間 約 {time.perf_counter() - t_tx:.1f}s")
            ptt.close()
        for c in (f"spur auto", f"attenuate {a0}", "resume"):
            try:
                sa.text(c)
                out(f"戻す: {c}")
            except Exception as e:
                out(f"戻す失敗: {c}: {e}")
        sa.close()

        # 一覧
        out("")
        out("===== 結果一覧（tinySA 入力端の値。dBc は同じ条件で測った搬送波との差）=====")
        out("送信  ATT spur RBW  種類        山の位置(fc差)   山dBm    dBc   山−中央値  幅−3dB   幅−10dB")
        for r in results:
            dbc = "   ---" if r["dbc"] is None else f"{r['dbc']:6.1f}"
            fl = "   ---" if r.get("floor") is None else f"{r['v'] - r['floor']:6.1f}"
            out(f"{r['tx']:4s} {r['att']:3d} {r['spur']:4s} {r['rbw']:3d}k {r['kind']:8s} {(r['f'] - fc) / 1e3:+10.1f}kHz {r['v']:8.2f} {dbc}   {fl}     {fmt_w(r['w3'])}  {fmt_w(r['w10'])}")
        out("目安：本物なら 幅は搬送波の形と同程度・dBc は条件によらずほぼ一定。搬送波より細い／条件で大きく変わる／消えるなら測定器起因の疑い")

        csv_path = os.path.join(here, f"t625_{stamp}.csv")
        with open(csv_path, "w", encoding="utf-8", newline="") as f:
            f.write("tx,att_dB,spur,rbw_kHz,kind,freq_Hz,level_dBm_raw\r\n")
            for t in raw:
                f.write(f"{t[0]},{t[1]},{t[2]},{t[3]},{t[4]},{int(t[5])},{t[6]:.2f}\r\n")
        out(f"生データ保存: {os.path.basename(csv_path)}（{len(raw)} 行）")
        log_path = os.path.join(here, f"t625_{stamp}_log.txt")
        with open(log_path, "w", encoding="utf-8") as f:
            f.write("\n".join(LOG_LINES) + "\n")
        print(f"ログ保存: {log_path}")


if __name__ == "__main__":
    main()
