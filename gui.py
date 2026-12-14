"""APSAM Tensile AMOP - window. Keep this file next to tensile_amop.py."""

import csv
import ctypes
import json
import os
import queue
import re
import shutil
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from types import SimpleNamespace
from tkinter import filedialog, messagebox, scrolledtext, ttk

import tensile_amop as core

E, T, S, U = core.E, core.T, core.S, core.U
SETTINGS = Path(os.environ.get("APPDATA", Path.home())) / "APSAM-Tensile" / "settings.json"
EXAMPLE_VALUES = {E: ("180", "220"), T: ("1.98", "2.42"), S: ("", "160"), U: ("", "0.025")}



BLUE, BLUE_DARK, GREEN = "#1f4e8c", "#14325c", "#2e8b57"


def resource_path(name):
    """Find a file next to gui.py, next to the exe, or bundled inside the exe."""
    folders = [Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent)),
               Path(sys.executable).parent, Path.cwd()]
    for folder in folders:
        candidate = folder / name
        if candidate.is_file():
            return candidate
    return None


def blend(c1, c2, t):
    a = [int(c1[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(c2[i:i + 2], 16) for i in (1, 3, 5)]
    return "#%02x%02x%02x" % tuple(round(x + (y - x) * t) for x, y in zip(a, b))


def heat(t):
    """Blue -> green -> yellow -> red, like a stress plot."""
    stops = ["#2b6cd8", "#2fb4c9", "#4cc36a", "#f2d23c", "#e8472f"]
    t = min(max(t, 0.0), 1.0) * (len(stops) - 1)
    i = min(int(t), len(stops) - 2)
    return blend(stops[i], stops[i + 1], t - i)


def find_ansys():
    versions = sorted(k for k in os.environ if re.fullmatch(r"AWP_ROOT\d+", k))
    return f"Ansys {versions[-1][8:]}" if versions else None


def find_optislang():
    try:
        from ansys.optislang.core.utils import get_osl_exec
        return "optiSLang" if get_osl_exec() else None
    except Exception:
        return None


def load_logo(max_height=64):
    """Show logo.png (put the EAH Jena logo next to this program) if it exists."""
    path = resource_path("logo.png")
    if not path:
        return None
    try:
        image = tk.PhotoImage(file=str(path))
    except tk.TclError:
        return None
    factor = max(1, -(-image.height() // max_height))
    return image.subsample(factor) if factor > 1 else image


def draw_banner(canvas, width, height, logo):
    steps = 80
    for i in range(steps):  # left-to-right blue gradient
        canvas.create_rectangle(width * i / steps, 0, width * (i + 1) / steps + 1, height,
                                fill=blend(BLUE_DARK, "#2f6fbf", i / (steps - 1)), outline="")
    for i in range(0, width, 28):  # faint grid, like drawing paper
        canvas.create_line(i, 0, i, height, fill=blend(BLUE_DARK, "#2f6fbf", i / width), width=1)
    canvas.create_rectangle(0, height - 5, width, height, fill="#f2b705", outline="")

    # logo or text badge
    if logo:
        w, h = logo.width(), logo.height()
        canvas.create_rectangle(30, 20, 30 + w + 18, 20 + h + 18, fill="white", outline="")
        canvas.create_image(39, 29, image=logo, anchor="nw")
        top = 20 + h + 18
    else:
        canvas.create_rectangle(30, 22, 200, 66, fill="white", outline="")
        canvas.create_text(115, 36, text="EAH Jena", font=("Segoe UI", 15, "bold"), fill=BLUE_DARK)
        canvas.create_text(115, 54, text="Ernst-Abbe-Hochschule", font=("Segoe UI", 8), fill="#5b6b7b")
        top = 66
    canvas.create_text(32, top + 52, text="APSAM Project", anchor="w", fill="white",
                       font=("Segoe UI", 32, "bold"))
    canvas.create_text(34, top + 96, text="Tensile specimen optimisation with AMOP", anchor="w",
                       fill="#cfe0f5", font=("Segoe UI", 11))
    canvas.create_text(34, top + 122, text="Ansys Workbench  +  optiSLang", anchor="w",
                       fill="#f2b705", font=("Segoe UI", 10, "bold"))

    # tensile specimen with a stress colour map in the gauge section
    cy = height // 2 + 4
    outline = [(470, cy - 42), (520, cy - 42), (548, cy - 16), (692, cy - 16), (720, cy - 42),
               (770, cy - 42), (770, cy + 42), (720, cy + 42), (692, cy + 16), (548, cy + 16),
               (520, cy + 42), (470, cy + 42)]
    canvas.create_polygon(outline, fill="#e8eef6", outline="white", width=2)
    pieces = 48
    for i in range(pieces):
        x0 = 548 + 144 * i / pieces
        t = 1 - abs(2 * (i + 0.5) / pieces - 1)  # highest in the middle
        canvas.create_rectangle(x0, cy - 15, x0 + 144 / pieces + 1, cy + 15, fill=heat(0.15 + 0.85 * t ** 1.6),
                                outline="")
    canvas.create_line(548, cy - 16, 692, cy - 16, fill="white", width=2)
    canvas.create_line(548, cy + 16, 692, cy + 16, fill="white", width=2)
    for x_from, x_to in ((462, 412), (778, 828)):
        canvas.create_line(x_from, cy, x_to, cy, arrow="last", width=5, fill="white", arrowshape=(14, 16, 6))
    canvas.create_text(437, cy - 18, text="F", fill="white", font=("Segoe UI", 12, "bold italic"))
    canvas.create_text(803, cy - 18, text="F", fill="white", font=("Segoe UI", 12, "bold italic"))
    canvas.create_text(620, cy + 66, text="thinnest specimen that stays within the stress and deformation limits",
                       fill="#cfe0f5", font=("Segoe UI", 9))


class Welcome(ttk.Frame):
    """Start screen. The main window only opens after both boxes are ticked."""

    def __init__(self, root, on_proceed):
        super().__init__(root)
        self.root = root
        root.title("APSAM Project - EAH Jena")
        width, height = 840, 600
        x, y = (root.winfo_screenwidth() - width) // 2, max(0, (root.winfo_screenheight() - height) // 3)
        root.geometry(f"{width}x{height}+{x}+{y}")
        root.resizable(False, False)
        self.pack(fill="both", expand=True)

        self.logo = load_logo()
        canvas = tk.Canvas(self, width=width, height=260, highlightthickness=0, bd=0)
        canvas.pack()
        draw_banner(canvas, width, 260, self.logo)

        box = ttk.LabelFrame(self, text=" Before you start - please confirm ", padding=14)
        box.pack(fill="x", padx=26, pady=(18, 6))
        self.ticks = {"ansys": tk.BooleanVar(), "osl": tk.BooleanVar()}
        self.hints = {}
        rows = (("ansys", "Ansys (Workbench / Mechanical) is installed, licensed and supported on this computer"),
                ("osl", "optiSLang is installed, licensed and supported on this computer"))
        for key, text in rows:
            row = ttk.Frame(box)
            row.pack(fill="x", pady=5)
            ttk.Checkbutton(row, text=text, variable=self.ticks[key]).pack(anchor="w")
            self.hints[key] = ttk.Label(row, text="checking...", style="Hint.TLabel")
            self.hints[key].pack(anchor="w", padx=(24, 0))
            self.ticks[key].trace_add("write", self.update_state)

        self.note = ttk.Label(self, text="", style="Hint.TLabel")
        self.note.pack(anchor="w", padx=28)
        bar = ttk.Frame(self)
        bar.pack(fill="x", padx=26, pady=12)
        self.go = ttk.Button(bar, text="Proceed  >", style="Run.TButton", state="disabled", command=on_proceed)
        self.go.pack(side="left")
        ttk.Button(bar, text="Exit", command=root.destroy).pack(side="left", padx=8)
        ttk.Label(self, text="APSAM Project  |  EAH Jena  |  Tensile AMOP tool", style="Hint.TLabel"
                  ).pack(side="bottom", pady=10)

        self.found = {}
        threading.Thread(target=self.detect, daemon=True).start()
        self.after(300, self.poll)
        self.update_state()

    def detect(self):
        self.found["ansys"], self.found["osl"] = find_ansys(), find_optislang()
        self.found["done"] = True

    def poll(self):
        if not self.found.get("done"):
            self.after(300, self.poll)
            return
        for key in ("ansys", "osl"):
            if self.found[key]:
                self.hints[key].configure(text=f"found on this computer: {self.found[key]}", foreground="#1e7a46")
            else:
                self.hints[key].configure(text="not found automatically - tick only if it is installed",
                                          foreground="#b36b00")

    def update_state(self, *_):
        ready = all(var.get() for var in self.ticks.values())
        self.go.configure(state="normal" if ready else "disabled")
        self.note.configure(text="All set - click Proceed." if ready else "Tick both boxes to continue.")


class Tip:
    """Small yellow help text that appears when the mouse rests on a widget."""

    def __init__(self, widget, text):
        self.widget, self.text, self.win = widget, text, None
        widget.bind("<Enter>", self.show)
        widget.bind("<Leave>", self.hide)

    def show(self, _event=None):
        if self.win:
            return
        x = self.widget.winfo_rootx() + 20
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 4
        self.win = tk.Toplevel(self.widget)
        self.win.wm_overrideredirect(True)
        self.win.wm_geometry(f"+{x}+{y}")
        tk.Label(self.win, text=self.text, background="#ffffe0", relief="solid", borderwidth=1,
                 justify="left", wraplength=340, padx=6, pady=3).pack()

    def hide(self, _event=None):
        if self.win:
            self.win.destroy()
            self.win = None


class QueueWriter:
    """Sends everything the script prints into the window."""

    def __init__(self, q):
        self.q = q

    def write(self, text):
        self.q.put(text)

    def flush(self):
        pass


def no_typing(prompt=""):
    raise RuntimeError("A field name in the optiSLang project was not recognised automatically. "
                       "Check the parameter and response names in the project.")


def kill_optislang():
    """Close every process this window started (optiSLang and its helpers).

    A stopped or failed run can leave optiSLang running, which locks the project and makes
    the next start fail with 'process start failed (returncode: 3)'."""
    try:
        import psutil
        for child in psutil.Process().children(recursive=True):
            try:
                child.kill()
            except Exception:
                pass
        return
    except ImportError:
        pass
    except Exception:
        return
    if os.name == "nt":  # fallback without psutil
        try:
            import subprocess
            command = ("Get-CimInstance Win32_Process | Where-Object { $_.ParentProcessId -eq %d } | "
                       "ForEach-Object { taskkill /F /T /PID $_.ProcessId }" % os.getpid())
            subprocess.run(["powershell", "-NoProfile", "-Command", command],
                           capture_output=True, timeout=30, creationflags=0x08000000)
        except Exception:
            pass


RUNS = SETTINGS.parent / "runs"


def fresh_copy(project):
    """Copy the .opf into a new folder so a cancelled run can never lock the original."""
    shutil.rmtree(RUNS, ignore_errors=True)  # throw away copies from earlier runs
    target = RUNS / time.strftime("%Y%m%d_%H%M%S")
    target.mkdir(parents=True, exist_ok=True)
    copy = target / project.name
    shutil.copy2(project, copy)
    print(f"Working on a fresh copy of the project: {copy}")
    return copy


def allow_stale_lock():
    """tensile_amop opens the project with force=False. Open with force=True instead, so a
    project that was 'not closed properly' by an earlier run no longer blocks the start."""
    try:
        import ansys.optislang.core as osl_core
        original = getattr(osl_core, "_apsam_original", None) or osl_core.Optislang
        osl_core._apsam_original = original

        def optislang(*args, **kwargs):
            kwargs["force"] = True
            return original(*args, **kwargs)

        osl_core.Optislang = optislang
    except Exception:
        pass


def nice(value):
    try:
        return f"{float(value):.4g}"
    except (TypeError, ValueError):
        return "-"


class App:
    def __init__(self, root):
        self.root = root
        root.title("APSAM Tensile AMOP")
        root.geometry(f"940x{min(860, root.winfo_screenheight() - 90)}+60+20")
        root.minsize(900, 560)
        root.resizable(True, True)
        self.apply_theme()

        self.q = queue.Queue()
        self.buffer = ""
        self.worker = None
        self.folder = None
        self.outcome = None
        self.closing = False
        self.finished = False
        self.stopping = False
        self.entries = {}
        self.limit = None
        self.limit_hit = False

        banner = ttk.Frame(root, style="Banner.TFrame", padding=(16, 12))
        banner.pack(fill="x")
        ttk.Label(banner, text="APSAM Project  -  Tensile specimen optimisation", style="BannerTitle.TLabel").pack(anchor="w")
        ttk.Label(banner, text="Find the thinnest specimen that stays within the stress and "
                  "deformation limits.", style="BannerSub.TLabel").pack(anchor="w")

        main = ttk.Frame(root, padding=12)
        main.pack(fill="both", expand=True)
        main.columnconfigure(0, weight=1)

        # 1. Project
        project = ttk.LabelFrame(main, text=" 1. Project ", padding=8)
        project.grid(row=2, column=0, sticky="we")
        project.columnconfigure(0, weight=1)
        self.path = tk.StringVar()
        entry = ttk.Entry(project, textvariable=self.path)
        entry.grid(row=0, column=0, sticky="we")
        Tip(entry, "The standalone optiSLang project (.opf) that contains your AMOP study.")
        ttk.Button(project, text="Browse...", command=self.browse).grid(row=0, column=1, padx=(6, 0))

        # 2 and 3. Settings side by side
        settings = ttk.Frame(main)
        settings.grid(row=3, column=0, sticky="we", pady=8)
        settings.columnconfigure(0, weight=1)
        settings.columnconfigure(1, weight=1)

        design = ttk.LabelFrame(settings, text=" 2. Design range ", padding=8)
        design.grid(row=0, column=0, sticky="nswe", padx=(0, 6))
        self.headers(design, "Minimum", "Maximum")
        self.add_field(design, 1, E, "Young's modulus", "GPa",
                       "Stiffness range the optimiser may use. Enter a minimum and a maximum. "
                       "Type the same number twice to keep it fixed.")
        self.add_field(design, 2, T, "Thickness", "mm",
                       "Thickness range the optimiser searches. This is the value being minimised.")

        limits = ttk.LabelFrame(settings, text=" 3. Limits (results must stay below) ", padding=8)
        limits.grid(row=0, column=1, sticky="nswe", padx=(6, 0))
        self.headers(limits, "Minimum (optional)", "Maximum")
        self.add_field(limits, 1, S, "Equivalent stress", "MPa",
                       "Highest allowed maximum equivalent stress. Usually only the maximum is needed.")
        self.add_field(limits, 2, U, "Total deformation", "mm",
                       "Highest allowed maximum total deformation. Usually only the maximum is needed.")

        # 4. Study size
        size = ttk.LabelFrame(main, text=" 4. Study size ", padding=8)
        size.grid(row=4, column=0, sticky="we")
        label = ttk.Label(size, text="Number of evaluated samples")
        label.grid(row=0, column=0, sticky="w", padx=(0, 10))
        self.samples = tk.StringVar(value="20")
        spin = ttk.Spinbox(size, from_=1, to=100000, increment=10, width=9, justify="right",
                           textvariable=self.samples)
        spin.grid(row=0, column=1)
        ttk.Label(size, text="designs   (e.g. 10 or 20;  empty = until AMOP converges)", style="Hint.TLabel").grid(row=0, column=2, sticky="w", padx=8)
        for widget in (label, spin):
            Tip(widget, "How many designs optiSLang may evaluate. When this many designs have been seen, "
                        "the study is stopped cleanly and the results so far are saved. "
                        "A few extra designs can finish before it stops. Fewer samples = faster but less accurate.")

        ttk.Label(main, text="Tip: leave a box empty to keep the value saved in the project. "
                  "Hover over a field for help.", style="Hint.TLabel").grid(row=5, column=0, sticky="nw", pady=(6, 0))

        # Buttons and status
        bar = ttk.Frame(main)
        bar.grid(row=6, column=0, sticky="we", pady=(8, 4))
        self.run_button = ttk.Button(bar, text="Solve", style="Run.TButton", command=self.start)
        self.run_button.pack(side="left")
        self.stop_button = ttk.Button(bar, text="Stop", style="Stop.TButton", command=self.stop,
                                      state="disabled")
        self.stop_button.pack(side="left", padx=6)
        ttk.Button(bar, text="Fill example values", command=self.fill_example).pack(side="left")
        ttk.Button(bar, text="Try demo (no Ansys needed)", command=self.demo).pack(side="left", padx=6)
        right = ttk.Frame(bar)
        right.pack(side="right")
        ttk.Button(right, text="Open results folder", command=self.open_results).pack(fill="x")
        amop_button = ttk.Button(right, text="Open AMOP result in optiSLang", command=self.open_amop_result)
        amop_button.pack(fill="x", pady=(4, 0))
        Tip(amop_button, "Opens the AMOP project of the latest study (run.opf) directly in optiSLang, "
                         "so you can look at the surrogate model and the CoP.")

        self.status = tk.StringVar(value="Ready.")
        self.status_label = ttk.Label(main, textvariable=self.status, style="StatusInfo.TLabel")
        self.status_label.grid(row=7, column=0, sticky="w")
        self.progress = ttk.Progressbar(main, mode="indeterminate")
        self.progress.grid(row=8, column=0, sticky="we", pady=(2, 8))

        # Results
        results = ttk.LabelFrame(main, text=" Results ", padding=8)
        results.grid(row=9, column=0, sticky="nswe")
        main.rowconfigure(9, weight=2)
        results.columnconfigure(0, weight=1)
        results.rowconfigure(1, weight=1)
        self.summary = tk.StringVar(value="Results appear here while the study runs.")
        ttk.Label(results, textvariable=self.summary, wraplength=860).grid(row=0, column=0, sticky="w")
        columns = ("thickness", "modulus", "stress", "deformation", "decision")
        self.table = ttk.Treeview(results, columns=columns, show="headings", height=6)
        for name, title, width in (("thickness", "Thickness (mm)", 110), ("modulus", "Young's modulus (GPa)", 150),
                                   ("stress", "Max stress (MPa)", 120), ("deformation", "Max deformation (mm)", 150),
                                   ("decision", "Result", 160)):
            self.table.heading(name, text=title)
            self.table.column(name, width=width, anchor="center")
        self.table.tag_configure("best", background="#c8efd4", foreground="#14532d",
                                 font=("Segoe UI", 9, "bold"))
        self.table.tag_configure("fail", background="#fdeceb", foreground="#9b2c24")
        scroll = ttk.Scrollbar(results, orient="vertical", command=self.table.yview)
        self.table.configure(yscrollcommand=scroll.set)
        self.table.grid(row=1, column=0, sticky="nswe", pady=4)
        scroll.grid(row=1, column=1, sticky="ns", pady=4)

        # Log (hidden until wanted)
        self.show_log = tk.BooleanVar(value=False)
        ttk.Checkbutton(main, text="Show technical log", variable=self.show_log,
                        command=self.toggle_log).grid(row=10, column=0, sticky="w", pady=(6, 0))
        self.log = scrolledtext.ScrolledText(main, height=8, state="disabled")
        self.log.grid(row=11, column=0, sticky="we")
        self.log.grid_remove()

        self.load_settings()
        root.protocol("WM_DELETE_WINDOW", self.quit)
        root.after(200, self.drain)

    # ---------- colours ----------
    def apply_theme(self):
        bg, blue, green, red = "#eef2f7", "#1f4e8c", "#2e8b57", "#c0392b"
        text, muted = "#1b2733", "#5b6b7b"
        style = ttk.Style()
        style.theme_use("clam")  # the only built-in theme that accepts custom colours everywhere
        self.root.configure(bg=bg)
        style.configure(".", background=bg, foreground=text, font=("Segoe UI", 10))
        style.configure("TLabelframe", background=bg, bordercolor="#b8c4d2")
        style.configure("TLabelframe.Label", background=bg, foreground=blue, font=("Segoe UI", 10, "bold"))
        style.configure("TCheckbutton", background=bg)
        style.configure("Hint.TLabel", foreground=muted)
        style.configure("Banner.TFrame", background=blue)
        style.configure("BannerTitle.TLabel", background=blue, foreground="white", font=("Segoe UI", 18, "bold"))
        style.configure("BannerSub.TLabel", background=blue, foreground="#cfe0f5")
        for name, colour in (("Info", blue), ("Ok", "#1e7a46"), ("Warn", "#b36b00"), ("Err", red)):
            style.configure(f"Status{name}.TLabel", foreground=colour, font=("Segoe UI", 10, "bold"))
        style.configure("TButton", background="#dbe4ef", padding=6, bordercolor="#b8c4d2")
        style.map("TButton", background=[("active", "#c9d6e6")])
        style.configure("Run.TButton", background=green, foreground="white", font=("Segoe UI", 10, "bold"))
        style.map("Run.TButton", background=[("disabled", "#a9cdb9"), ("active", "#25744a")],
                  foreground=[("disabled", "white")])
        style.configure("Stop.TButton", background=red, foreground="white", font=("Segoe UI", 10, "bold"))
        style.map("Stop.TButton", background=[("disabled", "#e6bdb8"), ("active", "#a52f23")],
                  foreground=[("disabled", "white")])
        style.configure("TProgressbar", troughcolor="#d5dde8", background=blue, bordercolor=bg)
        style.configure("Treeview", rowheight=24, fieldbackground="white")
        style.configure("Treeview.Heading", background=blue, foreground="white", font=("Segoe UI", 9, "bold"))
        style.map("Treeview.Heading", background=[("active", "#2a63ab")])

    def set_status(self, text):
        lowered = text.lower()
        if lowered.startswith("finished"):
            kind = "Ok"
        elif lowered.startswith("something went wrong"):
            kind = "Err"
        elif lowered.startswith("stop"):
            kind = "Warn"
        else:
            kind = "Info"
        self.status.set(text)
        self.status_label.configure(style=f"Status{kind}.TLabel")

    # ---------- layout helpers ----------
    def headers(self, frame, low, high):
        ttk.Label(frame, text=low, style="Hint.TLabel").grid(row=0, column=1)
        ttk.Label(frame, text=high, style="Hint.TLabel").grid(row=0, column=3)

    def add_field(self, frame, row, key, label, unit, tip):
        name = ttk.Label(frame, text=label)
        name.grid(row=row, column=0, sticky="w", padx=(0, 10), pady=5)
        low, high = tk.StringVar(), tk.StringVar()
        first = ttk.Entry(frame, textvariable=low, width=9, justify="right")
        first.grid(row=row, column=1)
        ttk.Label(frame, text="to").grid(row=row, column=2, padx=6)
        second = ttk.Entry(frame, textvariable=high, width=9, justify="right")
        second.grid(row=row, column=3)
        ttk.Label(frame, text=unit, style="Hint.TLabel").grid(row=row, column=4, sticky="w", padx=6)
        for widget in (name, first, second):
            Tip(widget, tip)
        self.entries[key] = (low, high)

    def toggle_log(self):
        if self.show_log.get():
            self.log.grid()
        else:
            self.log.grid_remove()

    def browse(self):
        chosen = filedialog.askopenfilename(title="Select your AMOP project",
                                            filetypes=[("optiSLang project", "*.opf")])
        if chosen:
            self.path.set(chosen)

    def fill_example(self):
        for key, (low, high) in EXAMPLE_VALUES.items():
            self.entries[key][0].set(low)
            self.entries[key][1].set(high)

    # ---------- remembered settings ----------
    def load_settings(self):
        try:
            data = json.loads(SETTINGS.read_text(encoding="utf-8"))
            self.path.set(data.get("path", ""))
            self.samples.set(data.get("samples", "20"))
            for key, (low, high) in self.entries.items():
                saved = data.get("values", {}).get(key, ["", ""])
                low.set(saved[0])
                high.set(saved[1])
        except (OSError, ValueError, IndexError, TypeError):
            pass

    def save_settings(self):
        data = {"path": self.path.get(), "samples": self.samples.get(),
                "values": {key: [low.get(), high.get()] for key, (low, high) in self.entries.items()}}
        try:
            SETTINGS.parent.mkdir(parents=True, exist_ok=True)
            SETTINGS.write_text(json.dumps(data, indent=2), encoding="utf-8")
        except OSError:
            pass

    # ---------- log, status, results ----------
    def say(self, text):
        self.log.configure(state="normal")
        self.log.insert("end", text)
        self.log.see("end")
        self.log.configure(state="disabled")

    def drain(self):
        chunks = []
        try:
            while True:
                chunks.append(self.q.get_nowait())
        except queue.Empty:
            pass
        if chunks:
            text = "".join(chunks)
            self.say(text)
            self.buffer += text
            *lines, self.buffer = self.buffer.split("\n")
            for line in lines:
                self.read_line(line.strip())
        if self.finished:
            self.finished = False
            self.done()
        self.root.after(200, self.drain)

    def read_line(self, line):
        match = re.match(r"Results folder:\s*(.+)", line)
        if match:
            self.folder = Path(match.group(1).strip())
        match = re.search(r"([A-Z_]+): (\d+) designs seen, (\d+) passing", line)
        if match:
            of = f" of {self.limit}" if self.limit else ""
            self.set_status(f"Running - {match.group(2)}{of} designs evaluated, {match.group(3)} passing")
            self.show_results()

    @staticmethod
    def read_csv(path):
        with path.open(newline="", encoding="utf-8-sig") as file:
            return list(csv.DictReader(file))

    def show_results(self):
        if not self.folder:
            return
        try:
            rows = self.read_csv(self.folder / "amop_designs.csv")
        except OSError:
            return
        passing = [r for r in rows if r.get("decision") == "PASS"]

        def thickness(row):
            try:
                return float(row[T])
            except (KeyError, TypeError, ValueError):
                return float("inf")

        rows.sort(key=lambda r: (r.get("decision") != "PASS", thickness(r)))
        best = min((thickness(r) for r in passing), default=None)
        self.table.delete(*self.table.get_children())
        for row in rows:
            ok = row.get("decision") == "PASS"
            tag = "best" if ok and thickness(row) == best else ("" if ok else "fail")
            self.table.insert("", "end", tags=(tag,), values=(
                nice(row.get(T)), nice(row.get(E)), nice(row.get(S)), nice(row.get(U)),
                "PASS" if ok else (row.get("decision") or "-").replace("_", " ").title()))
        if passing:
            top = next(r for r in passing if thickness(r) == best)
            self.summary.set(f"Thinnest passing design: {nice(top[T])} mm at {nice(top[E])} GPa "
                             f"(stress {nice(top[S])} MPa, deformation {nice(top[U])} mm). "
                             f"{len(passing)} of {len(rows)} designs pass.")
        else:
            self.summary.set(f"{len(rows)} designs evaluated, none pass yet.")

    # ---------- input ----------
    def read_values(self):
        values = {}
        for key, (low_var, high_var) in self.entries.items():
            low_text, high_text = low_var.get().strip(), high_var.get().strip()
            if not low_text and not high_text:
                continue
            label = core.LABELS[key]
            try:
                high = float(high_text.replace(",", ".")) if high_text else None
                low = float(low_text.replace(",", ".")) if low_text else None
            except ValueError:
                raise ValueError(f"{label}: please enter numbers only.")
            if high is None:
                raise ValueError(f"{label}: please enter a maximum.")
            if high <= 0 or (low is not None and not 0 <= low <= high):
                raise ValueError(f"{label}: values must be positive and the minimum cannot exceed the maximum.")
            if key in (E, T) and low is None:
                raise ValueError(f"{label}: please enter both a minimum and a maximum.")
            if key == T and low == high:
                raise ValueError("Thickness: the minimum must be below the maximum.")
            values[key] = (low, high)
        return values

    def read_samples(self):
        text = self.samples.get().strip()
        if not text:
            return None
        try:
            number = int(text)
        except ValueError:
            raise ValueError("Number of evaluated samples: please enter a whole number, or leave it empty.")
        if number < 1:
            raise ValueError("Number of evaluated samples: must be at least 1.")
        return number

    # ---------- running ----------
    def start(self):
        project = Path(self.path.get().strip().strip('"'))
        if project.suffix.lower() != ".opf" or not project.is_file():
            messagebox.showerror("Project", "Please choose your optiSLang project (.opf file) in step 1.")
            return
        try:
            values = self.read_values()
            samples = self.read_samples()
        except ValueError as exc:
            messagebox.showerror("Check your input", str(exc))
            return
        self.save_settings()
        self.limit = samples
        self.launch(lambda: self.job(project, values, samples))

    def demo(self):
        self.limit = None
        self.launch(core.example)

    def launch(self, target):
        if self.worker and self.worker.is_alive():
            return
        self.folder = None
        self.outcome = None
        self.stopping = False
        self.limit_hit = False
        self.buffer = ""
        self.table.delete(*self.table.get_children())
        self.summary.set("Starting...")
        self.set_status("Starting - optiSLang is opening, this can take a minute.")
        self.progress.start(12)
        self.run_button.configure(state="disabled")
        self.stop_button.configure(state="normal")
        self.worker = threading.Thread(target=self.wrap, args=(target,), daemon=True)
        self.worker.start()

    def limit_samples(self, limit):
        """Stop AMOP cleanly once `limit` designs have been seen. The script treats this like a
        normal Stop: it stops AMOP, saves, closes optiSLang and writes all result files."""
        original = getattr(core, "_apsam_collect", None) or core.collect
        core._apsam_collect = original
        state = {"fired": False}

        def collect(amop, records, names, bounds, additional_checks, final=False):
            original(amop, records, names, bounds, additional_checks, final)
            if limit and not final and not state["fired"] and len(records) >= limit:
                state["fired"] = True
                self.limit_hit = True
                print(f"Sample limit of {limit} reached - stopping AMOP and saving the results.", flush=True)
                raise KeyboardInterrupt

        core.collect = collect

    def job(self, project, values, samples=None):
        # Answer the script's questions from the window instead of the keyboard.
        core.ask_bounds = lambda key, default: values.get(key, default)
        core.input = no_typing
        self.limit_samples(samples)
        allow_stale_lock()
        core.run_project(fresh_copy(project.expanduser().resolve()))

    def wrap(self, target):
        old_out, old_err = sys.stdout, sys.stderr
        sys.stdout = sys.stderr = QueueWriter(self.q)
        try:
            target()
            self.outcome = ("ok", "")
        except KeyboardInterrupt:
            self.outcome = ("stopped", "")
        except (Exception, SystemExit) as exc:
            if self.stopping:
                self.outcome = ("stopped", "")
            else:
                self.outcome = ("error", str(exc))
                self.q.put(f"\nERROR: {exc}\n")
        finally:
            sys.stdout, sys.stderr = old_out, old_err
            kill_optislang()
            self.finished = True

    def done(self):
        self.progress.stop()
        self.run_button.configure(state="normal")
        self.stop_button.configure(state="disabled")
        self.drain_now()
        self.show_results()
        kind, message = self.outcome or ("ok", "")
        if kind == "ok" and self.limit_hit:
            self.set_status(f"Finished. Stopped at the limit of {self.limit} samples. "
                            "Results are saved in the results folder.")
        elif kind == "ok":
            self.set_status("Finished. Results are saved in the results folder.")
        elif kind == "stopped":
            self.set_status("Stopped. Designs evaluated so far are saved.")
        else:
            self.set_status("Something went wrong. Tick 'Show technical log' for details.")
            messagebox.showerror("Study failed", message or "Unknown error.")
        if self.closing:
            self.root.destroy()

    def drain_now(self):
        try:
            while True:
                text = self.q.get_nowait()
                self.say(text)
                self.buffer += text
        except queue.Empty:
            pass
        *lines, self.buffer = self.buffer.split("\n")
        for line in lines:
            match = re.match(r"Results folder:\s*(.+)", line.strip())
            if match:
                self.folder = Path(match.group(1).strip())

    def stop(self):
        """Ask the script to stop. It stops AMOP, saves and closes optiSLang itself.
        Only if that takes longer than 90 seconds is optiSLang closed by force."""
        if self.worker and self.worker.is_alive():
            self.set_status("Stopping... optiSLang is closing, this can take up to a minute.")
            self.stopping = True
            worker = self.worker
            ctypes.pythonapi.PyThreadState_SetAsyncExc(
                ctypes.c_ulong(worker.ident), ctypes.py_object(KeyboardInterrupt))

            def last_resort():
                worker.join(90)
                if worker.is_alive():
                    kill_optislang()

            threading.Thread(target=last_resort, daemon=True).start()

    def open_results(self):
        target = self.folder if self.folder and self.folder.exists() else core.OUTPUT_ROOT
        target.mkdir(parents=True, exist_ok=True)
        os.startfile(target)

    def latest_amop_file(self):
        if self.folder and (self.folder / "run.opf").is_file():
            return self.folder / "run.opf"
        try:
            found = sorted(core.OUTPUT_ROOT.glob("amop_*/run.opf"), key=lambda f: f.stat().st_mtime, reverse=True)
        except OSError:
            found = []
        return found[0] if found else None

    def open_amop_result(self):
        if self.worker and self.worker.is_alive():
            messagebox.showinfo("AMOP result", "The study is still running. Open the AMOP result after it has finished.")
            return
        target = self.latest_amop_file()
        if not target:
            messagebox.showinfo("AMOP result", "No AMOP result found yet. Press Solve first.")
            return
        try:
            os.startfile(target)
        except OSError as exc:
            messagebox.showerror("AMOP result", f"Could not open {target.name} automatically ({exc}).\n"
                                 f"Open optiSLang and choose this file:\n{target}")

    def quit(self):
        self.save_settings()
        if self.worker and self.worker.is_alive():
            if messagebox.askokcancel("Quit", "A study is still running. Stop it and close the window?"):
                self.closing = True
                self.stop()
            return
        self.root.destroy()


def main():
    root = tk.Tk()
    App.apply_theme(SimpleNamespace(root=root))  # same colours on the start screen
    welcome = Welcome(root, lambda: (welcome.destroy(), App(root)))
    root.mainloop()


if __name__ == "__main__":
    main()
