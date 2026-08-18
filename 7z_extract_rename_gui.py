# -*- coding: utf-8 -*-
"""
7z 解压 + 重命名 工具（tkinter GUI）
功能：扫描输入文件夹中的压缩文件（.7z/.rar/.zip/.tar/.gz），
      用 7-Zip 解压到输出文件夹，并把解压出的文件重命名为「压缩包基名 + 原扩展名」。
规则：
  - 压缩包内只有一个文件：解压后重命名为 <压缩包基名><原扩展名>
  - 压缩包内有多个文件：跳过，日志提示（不做重命名）
  - 重命名目标已存在：跳过重命名，保留解压文件，日志提示
兼容 Python 3.9。
"""

import os
import re
import shutil
import subprocess
import threading
import queue
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

try:
    import winreg
except ImportError:  # 非 Windows 环境（理论上不会出现）
    winreg = None

# ----------------------------- 常量 -----------------------------

SEVENZ_DEFAULT = r"E:\7zip\7-Zip\7z.exe"   # 本机 7-Zip 安装路径
# 常见安装位置（自动检测用）
SEVENZ_COMMON_PATHS = [
    r"C:\Program Files\7-Zip\7z.exe",
    r"C:\Program Files (x86)\7-Zip\7z.exe",
    os.path.expandvars(r"%ProgramFiles%\7-Zip\7z.exe"),
    os.path.expandvars(r"%ProgramFiles(x86)%\7-Zip\7z.exe"),
    os.path.expandvars(r"%LOCALAPPDATA%\Programs\7-Zip\7z.exe"),
]
DEFAULT_PASSWORD = "qinglanhua.net"
ARCHIVE_EXTS = {".7z", ".rar", ".zip", ".tar", ".gz"}
EXTRACT_TIMEOUT = 10800  # 解压超时上限（秒），大文件可调

# 7z l 输出中文件行的正则：
# 2026-06-17 07:18:01 ....A   1423034837   1423034848  52159.mp4
# 注意：solid 压缩包中后续文件的 Compressed 列为空（省略），故用 (\d+)?。
# attr 列形如 ....A（文件）/ D....（目录）；汇总行 "N files" 无 attr，不会误匹配。
FILE_LINE_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}\s+"
    r"([.DRAHS]+[A-Z]?)\s+(\d+)\s+(\d+)?\s+(.+)$"
)

# ----------------------------- 7z 封装 -----------------------------


def find_7z():
    """自动检测 7z.exe，按优先级：本机默认路径 → PATH → 常见安装位置 → 注册表。"""
    # 1) 本机默认路径
    if os.path.exists(SEVENZ_DEFAULT):
        return SEVENZ_DEFAULT
    # 2) PATH 中的 7z.exe / 7z
    for name in ("7z.exe", "7z"):
        p = shutil.which(name)
        if p:
            return p
    # 3) 常见安装位置
    for p in SEVENZ_COMMON_PATHS:
        if os.path.exists(p):
            return p
    # 4) 注册表安装信息（7-Zip 安装时写入 Path 值）
    if winreg is not None:
        for hive, subkey in (
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\7-Zip"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\7-Zip"),
            (winreg.HKEY_CURRENT_USER, r"SOFTWARE\7-Zip"),
        ):
            try:
                with winreg.OpenKey(hive, subkey) as key:
                    path, _ = winreg.QueryValueEx(key, "Path")
                    cand = os.path.join(path, "7z.exe")
                    if os.path.exists(cand):
                        return cand
            except OSError:
                continue
    return None


def run_7z(sevenz, args, password, timeout=EXTRACT_TIMEOUT):
    """运行 7z，返回 (returncode, text)。强制 UTF-8 输出以正确解析中文文件名。"""
    cmd = [sevenz, "-sccUTF-8"] + args
    if password is not None:
        cmd.append("-p%s" % password)
    proc = subprocess.run(
        cmd,
        capture_output=True,
        timeout=timeout,
    )
    raw = proc.stdout + proc.stderr
    text = raw.decode("utf-8", errors="replace")
    return proc.returncode, text


def parse_7z_list(text):
    """解析 7z l 输出，返回 (entries, is_password_error)。
    entries: [(size:int, name:str), ...] 只含文件（不含目录）。"""
    entries = []
    for line in text.splitlines():
        m = FILE_LINE_RE.match(line)
        if not m:
            continue
        attr, size, name = m.group(1), int(m.group(2)), m.group(4).strip()
        # 目录行的 attr 以 D 开头，跳过
        if attr.startswith("D"):
            continue
        if name:
            entries.append((size, name))
    is_password_error = bool(re.search(r"(?i)wrong password", text))
    return entries, is_password_error


# ----------------------------- 核心处理逻辑 -----------------------------


def process_one_archive(sevenz, archive_path, out_dir, password, log):
    """处理单个压缩包：解压 + 重命名。log 为回调函数 log(str)。"""
    arc_name = os.path.basename(archive_path)
    base_name, _ = os.path.splitext(arc_name)
    log("---- 处理：%s" % arc_name)

    # 1) 查看内容，确认密码、文件数量
    rc, text = run_7z(sevenz, ["l", archive_path], password, timeout=300)
    entries, pwd_err = parse_7z_list(text)
    if pwd_err:
        log("[错误] 解压密码不正确（Wrong password），跳过：%s" % arc_name)
        return False
    if rc != 0:
        log("[错误] 无法读取压缩包（返回码 %d），跳过：%s" % (rc, arc_name))
        log("       7z 输出：%s" % text.strip().splitlines()[-1] if text.strip() else "")
        return False

    if len(entries) == 0:
        log("[跳过] 压缩包内没有可解压的文件：%s" % arc_name)
        return False

    if len(entries) > 1:
        names = "、".join(n for _, n in entries[:10])
        more = " 等 %d 个文件" % len(entries) if len(entries) > 10 else ""
        log("[跳过] 压缩包内有 %d 个文件，本程序只处理单文件压缩包：%s" % (len(entries), arc_name))
        log("       解压出的文件：%s%s" % (names, more))
        return False

    # 2) 单文件：解压
    size, inner_name = entries[0]
    log("[解压] %s → %s（%s 字节）" % (inner_name, out_dir, size))
    os.makedirs(out_dir, exist_ok=True)
    try:
        rc, text = run_7z(sevenz, ["x", "-y", "-o%s" % out_dir, archive_path], password)
    except subprocess.TimeoutExpired:
        log("[错误] 解压超时，跳过：%s" % arc_name)
        return False
    if rc != 0 or "Everything is Ok" not in text:
        if re.search(r"(?i)wrong password", text):
            log("[错误] 解压密码不正确（Wrong password），跳过：%s" % arc_name)
        else:
            log("[错误] 解压失败（返回码 %d），跳过：%s" % (rc, arc_name))
        return False

    # 3) 重命名：<压缩包基名><原扩展名>
    src_path = os.path.join(out_dir, inner_name)
    if not os.path.exists(src_path):
        log("[错误] 解压后未找到文件：%s" % src_path)
        return False

    ext = os.path.splitext(inner_name)[1]
    dst_name = base_name + ext
    dst_path = os.path.join(out_dir, dst_name)

    if os.path.abspath(src_path) == os.path.abspath(dst_path):
        log("[完成] 解压文件名已符合命名，无需重命名：%s" % dst_name)
        return True

    if os.path.exists(dst_path):
        log("[跳过] 重命名目标已存在，避免误覆盖：%s" % dst_path)
        return False

    try:
        os.rename(src_path, dst_path)
    except OSError as e:
        log("[错误] 重命名失败：%s（%s）" % (dst_path, e))
        return False

    # 4) 校验大小
    ok = os.path.getsize(dst_path) == size
    log("[%s] 重命名完成：%s → %s（%s 字节）"
        % ("完成" if ok else "警告：大小不一致", inner_name, dst_name, os.path.getsize(dst_path)))
    return ok


def process_folder(sevenz, input_dir, out_dir, password, log):
    """扫描输入文件夹中的压缩文件并逐个处理。返回 (ok_count, skip_count, fail_count)。"""
    if not os.path.isdir(input_dir):
        log("[错误] 输入文件夹不存在：%s" % input_dir)
        return 0, 0, 0

    archives = [
        os.path.join(input_dir, f)
        for f in sorted(os.listdir(input_dir))
        if os.path.isfile(os.path.join(input_dir, f))
        and os.path.splitext(f)[1].lower() in ARCHIVE_EXTS
    ]
    if not archives:
        log("[提示] 输入文件夹中没有找到压缩文件：%s" % input_dir)
        return 0, 0, 0

    log("找到 %d 个压缩文件，开始处理……" % len(archives))
    ok = skip = fail = 0
    for i, arc in enumerate(archives, 1):
        log("[进度] %d/%d" % (i, len(archives)))
        if process_one_archive(sevenz, arc, out_dir, password, log):
            ok += 1
        else:
            # 区分"跳过"与"失败"：跳过是正常行为（多文件/密码错），失败是解压异常
            skip += 1
        log("")
    log("==== 全部处理完毕：成功 %d，跳过 %d ====" % (ok, skip))
    return ok, skip, fail


# ----------------------------- GUI -----------------------------


class App:
    def __init__(self, root):
        self.root = root
        self.root.title("7z 解压并重命名")
        self.root.geometry("720x520")
        self.root.minsize(600, 420)

        self.msg_queue = queue.Queue()
        self.working = False

        self._build_ui()

        # 启动时自动检测 7-Zip 并填入路径框（找不到则留空，状态栏提示）
        auto = find_7z()
        if auto:
            self.var_sevenz.set(auto)
            self.var_status.set("就绪（已找到 7-Zip：%s）" % auto)
        else:
            self.var_status.set("未检测到 7-Zip，请手动指定路径或安装 7-Zip")

        # 轮询处理线程发来的日志
        self.root.after(100, self._drain_queue)

    def _build_ui(self):
        pad = {"padx": 8, "pady": 4}
        frm = ttk.Frame(self.root, padding=12)
        frm.pack(fill="both", expand=True)

        # 输入文件夹
        row = ttk.Frame(frm)
        row.pack(fill="x", **pad)
        ttk.Label(row, text="输入文件夹：", width=11).pack(side="left")
        self.var_in = tk.StringVar()
        ent_in = ttk.Entry(row, textvariable=self.var_in)
        ent_in.pack(side="left", fill="x", expand=True)
        ttk.Button(row, text="浏览…", command=self._pick_in).pack(side="left", padx=(6, 0))

        # 输出文件夹
        row = ttk.Frame(frm)
        row.pack(fill="x", **pad)
        ttk.Label(row, text="输出文件夹：", width=11).pack(side="left")
        self.var_out = tk.StringVar()
        ent_out = ttk.Entry(row, textvariable=self.var_out)
        ent_out.pack(side="left", fill="x", expand=True)
        ttk.Button(row, text="浏览…", command=self._pick_out).pack(side="left", padx=(6, 0))

        # 7-Zip 路径（留空自动检测）
        row = ttk.Frame(frm)
        row.pack(fill="x", **pad)
        ttk.Label(row, text="7-Zip 路径：", width=11).pack(side="left")
        self.var_sevenz = tk.StringVar()
        ent_sevenz = ttk.Entry(row, textvariable=self.var_sevenz)
        ent_sevenz.pack(side="left", fill="x", expand=True)
        ttk.Button(row, text="自动检测", command=self._detect_sevenz).pack(
            side="left", padx=(6, 0)
        )
        ttk.Label(
            row, text="留空=自动检测", foreground="#888888"
        ).pack(side="left", padx=(6, 0))

        # 解压密码
        row = ttk.Frame(frm)
        row.pack(fill="x", **pad)
        ttk.Label(row, text="解压密码：", width=11).pack(side="left")
        self.var_pwd = tk.StringVar(value=DEFAULT_PASSWORD)
        self.ent_pwd = ttk.Entry(row, textvariable=self.var_pwd, show="*")
        self.ent_pwd.pack(side="left", fill="x", expand=True)
        self.chk_show = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            row, text="显示", variable=self.chk_show, command=self._toggle_pwd
        ).pack(side="left", padx=(6, 0))

        # 开始按钮
        self.btn_start = ttk.Button(frm, text="开始处理", command=self._start)
        self.btn_start.pack(fill="x", **pad)

        # 日志区
        ttk.Label(frm, text="处理日志：").pack(anchor="w", **pad)
        self.txt_log = tk.Text(frm, height=16, wrap="word", state="disabled")
        self.txt_log.pack(fill="both", expand=True, **pad)
        sb = ttk.Scrollbar(self.txt_log, command=self.txt_log.yview)
        sb.pack(side="right", fill="y")
        self.txt_log.configure(yscrollcommand=sb.set)

        # 状态栏
        self.var_status = tk.StringVar(value="就绪")
        ttk.Label(frm, textvariable=self.var_status, relief="sunken").pack(
            fill="x", side="bottom", **pad
        )

    def _pick_in(self):
        d = filedialog.askdirectory(title="选择输入文件夹")
        if d:
            self.var_in.set(d)

    def _pick_out(self):
        d = filedialog.askdirectory(title="选择输出文件夹")
        if d:
            self.var_out.set(d)

    def _toggle_pwd(self):
        self.ent_pwd.configure(show="" if self.chk_show.get() else "*")

    def _log(self, msg):
        self.msg_queue.put(str(msg))

    def _drain_queue(self):
        done_msgs = []
        try:
            while True:
                msg = self.msg_queue.get_nowait()
                if msg.startswith("__DONE__|"):
                    done_msgs.append(msg)
                else:
                    self.txt_log.configure(state="normal")
                    self.txt_log.insert("end", msg + "\n")
                    self.txt_log.see("end")
                    self.txt_log.configure(state="disabled")
        except queue.Empty:
            pass
        for m in done_msgs:
            _, ok, skip, fail = m.split("|")
            self._on_done(int(ok), int(skip), int(fail))
        self.root.after(100, self._drain_queue)

    def _detect_sevenz(self):
        """重新自动检测 7-Zip 并填入路径框。"""
        auto = find_7z()
        if auto:
            self.var_sevenz.set(auto)
            self.var_status.set("已找到 7-Zip：%s" % auto)
        else:
            self.var_sevenz.set("")
            self.var_status.set("未检测到 7-Zip，请手动指定路径或安装 7-Zip")

    def _start(self):
        if self.working:
            return
        in_dir = self.var_in.get().strip().strip('"')
        out_dir = self.var_out.get().strip().strip('"')
        pwd = self.var_pwd.get().strip()
        sevenz = self.var_sevenz.get().strip().strip('"')

        if not in_dir:
            messagebox.showwarning("提示", "请填写输入文件夹。")
            return
        if not out_dir:
            messagebox.showwarning("提示", "请填写输出文件夹。")
            return
        # 7-Zip 路径：优先用用户填写的，留空则自动检测
        if not sevenz:
            sevenz = find_7z()
        if not sevenz or not os.path.isfile(sevenz):
            messagebox.showerror(
                "错误",
                "未找到可用的 7-Zip（7z.exe）。\n"
                "请确认已安装 7-Zip，或在\"7-Zip 路径\"栏手动指定 7z.exe 位置。",
            )
            return

        self.working = True
        self.btn_start.configure(state="disabled")
        self.var_status.set("处理中……")
        self.txt_log.configure(state="normal")
        self.txt_log.delete("1.0", "end")
        self.txt_log.configure(state="disabled")

        pwd_arg = pwd if pwd else None  # None 表示用空密码
        t = threading.Thread(
            target=self._worker,
            args=(sevenz, in_dir, out_dir, pwd_arg),
            daemon=True,
        )
        t.start()

    def _worker(self, sevenz, in_dir, out_dir, pwd):
        ok, skip, fail = process_folder(sevenz, in_dir, out_dir, pwd, self._log)
        self.msg_queue.put("__DONE__|%d|%d|%d" % (ok, skip, fail))

    def _on_done(self, ok, skip, fail):
        self.working = False
        self.btn_start.configure(state="normal")
        self.var_status.set("完成：成功 %d，跳过 %d" % (ok, skip))
        messagebox.showinfo("完成", "处理完毕。\n成功：%d 个\n跳过：%d 个" % (ok, skip))


def main():
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
