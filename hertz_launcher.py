"""Hertz Launcher - a small Minecraft: Java Edition launcher.

Setup:  pip install minecraft-launcher-lib
Run:    python hertz_launcher.py
"""
import asyncio
import base64
import hashlib
import io
import json
import math
import os
import random
import secrets
import shutil
import zipfile
import re
import secrets
import subprocess
import sys
import threading
import time
import tkinter as tk
import webbrowser
import zlib
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from tkinter import font as tkfont, filedialog, messagebox, simpledialog, ttk

import minecraft_launcher_lib as mll
import requests

# Paste your Azure "Application (client) ID" here.
CLIENT_ID = "ba6b9114-b2ed-4c98-8253-ef5fb2478c7b"

HOME = Path.home() / ".hertzlauncher"
GAME_DIR = HOME / "game"
CONFIG = HOME / "config.json"
BG, FG, DIM, LIT = "#17132b", "#f1eefc", "#453d70", "#62e6ff"
SIDE, CARD, MUTED = "#100d20", "#231d40", "#a9a2cc"
BANNERS = ["#5b4bc4", "#1f7f9c", "#8a3f9e"]


def load_config():
    try:
        return json.loads(CONFIG.read_text())
    except (OSError, ValueError):
        return {}


def save_config(data):
    HOME.mkdir(parents=True, exist_ok=True)
    CONFIG.write_text(json.dumps(data))
    CONFIG.chmod(0o600)  # holds your login token, so keep it private


if load_config().get("theme") == "Light":
    BG, FG, DIM, LIT = "#f4f2fb", "#1d1833", "#c9c2e8", "#0f7f96"
    SIDE, CARD, MUTED = "#e6e2f5", "#ffffff", "#5d5685"

LOG = HOME / "log.txt"


def browser_login():
    """Sign in through the browser and catch the redirect on localhost."""
    result = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if "code=" in self.path or "error=" in self.path:
                result["path"] = self.path
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"You can close this tab and return to Hertz Launcher.")

        def log_message(self, *args):
            pass

    with HTTPServer(("localhost", 0), Handler) as server:
        server.timeout = 180
        redirect = f"http://localhost:{server.server_port}"
        url, state, verifier = mll.microsoft_account.get_secure_login_data(CLIENT_ID, redirect)
        webbrowser.open(url)
        while "path" not in result:
            server.timeout_hit = False
            server.handle_timeout = lambda: setattr(server, "timeout_hit", True)
            server.handle_request()
            if server.timeout_hit:
                raise TimeoutError("Sign-in timed out. Press Sign in to try again.")

    code = mll.microsoft_account.parse_auth_code_url(redirect + result["path"], state)
    return mll.microsoft_account.complete_login(CLIENT_ID, None, redirect, code, verifier)


MODRINTH = "https://api.modrinth.com/v2/version_files"
AGENT = {"User-Agent": "HertzLauncher/0.2"}


def mod_folder(item):
    return HOME / "instances" / str(item["id"]) / "mods"


CODES_URL = "https://qrpxnqnkvriihvdjnfpk.supabase.co/rest/v1/rpc/"
CODES_KEY = "sb_publishable_uhEZXRBYJWXcAkep3zr40Q_IPBegim3"


def online(function, **values):
    reply = requests.post(CODES_URL + function, json=values, timeout=15,
                          headers={"apikey": CODES_KEY})
    reply.raise_for_status()
    return reply.json()


def pack_data(item):
    mods = sorted(mod_folder(item).glob("*.jar"))
    return json.dumps({"n": item["name"], "v": item["version"], "f": item["fabric"],
                       "m": [hashlib.sha1(p.read_bytes()).hexdigest() for p in mods]
                       or item.get("mods", [])})


def read_code(code):
    code = code.strip()
    if code.startswith("HZ-"):  # old long codes still work
        data = json.loads(zlib.decompress(base64.urlsafe_b64decode(code[3:])))
    else:
        data = json.loads(online("get_code", p_code=code.upper()))
    mods = [h for h in data["m"] if re.fullmatch("[0-9a-f]{40}", h)]
    return {"name": str(data["n"])[:24], "version": str(data["v"]),
            "fabric": bool(data["f"]), "mods": mods}


def download_mods(item, say):
    """Fetch a shared instance's mods. Only files listed on Modrinth are used."""
    if not item.get("mods"):
        return
    reply = requests.post(MODRINTH, headers=AGENT, timeout=30,
                          json={"hashes": item["mods"], "algorithm": "sha1"})
    reply.raise_for_status()
    mod_folder(item).mkdir(parents=True, exist_ok=True)
    for sha, version in reply.json().items():
        for file in version["files"]:
            if file["hashes"]["sha1"] == sha:
                say(f"Downloading {file['filename']}")
                got = requests.get(file["url"], headers=AGENT, timeout=120)
                got.raise_for_status()
                (mod_folder(item) / Path(file["filename"]).name).write_bytes(got.content)


DISCORD_ID = "1581428236049457375"
IDLE = "Idling in the launcher"


API = "https://api.modrinth.com/v2"


def get_json(url, **params):
    reply = requests.get(url, params=params, headers=AGENT, timeout=30)
    reply.raise_for_status()
    return reply.json()


def add_mod(project, item, say, seen=None):
    """Download a Modrinth mod and the mods it requires."""
    seen = set() if seen is None else seen
    if project in seen:
        return
    seen.add(project)
    found = get_json(f"{API}/project/{project}/version", loaders='["fabric"]',
                     game_versions=json.dumps([item["version"]]))
    if not found:
        raise ValueError(f"A needed mod has no Fabric build for {item['version']}")
    files = found[0]["files"]
    file = next((f for f in files if f["primary"]), files[0])
    say(f"Downloading {file['filename']}")
    data = requests.get(file["url"], headers=AGENT, timeout=120).content
    if hashlib.sha1(data).hexdigest() != file["hashes"]["sha1"]:
        raise ValueError("Download was damaged. Try again.")
    mod_folder(item).mkdir(parents=True, exist_ok=True)
    (mod_folder(item) / Path(file["filename"]).name).write_bytes(data)
    for need in found[0]["dependencies"]:
        if need["dependency_type"] == "required" and need["project_id"]:
            add_mod(need["project_id"], item, say, seen)


def apply_background(folder, version):
    """Turn the chosen picture into a resource pack for the title screen."""
    picture, pack = folder / "background.png", folder / "resourcepacks" / "hertz_background"
    if not picture.exists():
        shutil.rmtree(pack, ignore_errors=True)
        return
    from PIL import Image, ImageOps
    with zipfile.ZipFile(GAME_DIR / "versions" / version / f"{version}.jar") as jar:
        info = json.loads(jar.read("version.json"))
    formats = info["pack_version"]
    number = formats.get("resource_major", formats.get("resource"))
    meta = {"description": "Hertz background"}
    meta.update({"min_format": number, "max_format": number} if number >= 65
                else {"pack_format": number})
    faces = pack / "assets/minecraft/textures/gui/title/background"
    faces.mkdir(parents=True, exist_ok=True)
    (pack / "pack.mcmeta").write_text(json.dumps({"pack": meta}))
    side = ImageOps.fit(Image.open(picture).convert("RGB"), (1024, 1024))
    plain = Image.new("RGB", (1024, 1024), side.resize((1, 1)).getpixel((0, 0)))
    for n in range(6):
        (side if n < 4 else plain).save(faces / f"panorama_{n}.png")

    options = folder / "options.txt"
    lines = (options.read_text(encoding="utf-8").splitlines() if options.exists()
             else [f"version:{info['world_version']}"])
    old = next((x for x in lines if x.startswith("resourcePacks:")), None)
    packs = json.loads(old.split(":", 1)[1]) if old else ["vanilla"]
    if "file/hertz_background" not in packs:
        packs.append("file/hertz_background")
    lines = [x for x in lines if x != old] + ["resourcePacks:" + json.dumps(packs)]
    options.write_text("\n".join(lines) + "\n", encoding="utf-8")


def blend(a, b, amount):
    return "#" + "".join(f"{int(int(a[i:i+2], 16) * (1 - amount) + int(b[i:i+2], 16) * amount):02x}"
                         for i in (1, 3, 5))


def rounded(canvas, x1, y1, x2, y2, color, r=12):
    points = [x1+r, y1, x2-r, y1, x2, y1, x2, y1+r, x2, y2-r, x2, y2, x2-r, y2,
              x1+r, y2, x1, y2, x1, y2-r, x1, y1+r, x1, y1]
    return canvas.create_polygon(points, smooth=True, fill=color, outline="")


class RoundButton(tk.Canvas):
    """A rounded button that lights up under the mouse."""

    def __init__(self, parent, text, command, color, fg):
        self.font = tkfont.Font(family="Segoe UI", size=10, weight="bold")
        super().__init__(parent, bg=parent["bg"], highlightthickness=0, cursor="hand2",
                         width=self.font.measure(text) + 26, height=32)
        self.text, self.command, self.color, self.fg = text, command, color, fg
        self.over, self.marked, self.enabled = False, False, True
        self.bind("<Configure>", lambda e: self.draw())
        self.bind("<Enter>", lambda e: self.hover(True))
        self.bind("<Leave>", lambda e: self.hover(False))
        self.bind("<ButtonRelease-1>", lambda e: self.enabled and self.over and self.command())

    def hover(self, over):
        self.over = over
        self.draw()

    def draw(self):
        self.delete("all")
        w, h = max(self.winfo_width(), int(self["width"])), int(self["height"])
        color = blend(self.color, self.fg, 0.14) if self.over and self.enabled else self.color
        rounded(self, 0, 0, w, h, color)
        if self.marked:
            rounded(self, 2, 7, 7, h - 7, LIT, 2)
        self.create_text(w / 2, h / 2, text=self.text, fill=self.fg, font=self.font)

    def config(self, text=None, bg=None, state=None):
        self.text = self.text if text is None else text
        self.color = self.color if bg is None else bg
        self.enabled = self.enabled if state is None else state != "disabled"
        self.draw()


PVP_MODS = ["sodium", "lithium", "ferrite-core", "immediatelyfast", "entityculling"]
PVP_JAVA = ["-XX:+UseG1GC", "-XX:+UnlockExperimentalVMOptions", "-XX:MaxGCPauseMillis=30",
            "-XX:+ParallelRefProcEnabled", "-XX:+DisableExplicitGC"]


VERSION = "1.0"
UPDATE_URL = "https://raw.githubusercontent.com/nuttybuddy016-cloud/hertz-launcher/main/hertz_launcher.py"
CRASHES = [("OutOfMemoryError", "Minecraft ran out of memory. Raise Memory in Settings."),
           ("Incompatible mod", "Mods clash or are missing something. Turn off recent ones in Manage mods."),
           ("Mixin apply", "A mod doesn't match this version. Update or turn off mods."),
           ("UnsupportedClassVersionError", "A mod needs a different Java or Minecraft version."),
           ("GLFW error", "Graphics problem. Update your graphics driver.")]


def numbers(version):
    return [int(part) for part in version.split(".")]


class Launcher:
    def __init__(self, root):
        self.root, self.config = root, load_config()
        self.account, self.busy, self.versions = None, False, []
        self.progress, self.maximum = 0, 1
        if "hertz_id" not in self.config:
            self.store("hertz_id", secrets.token_hex(6).upper())
        self.activity = IDLE
        threading.Thread(target=self.discord, daemon=True).start()
        root.title("Hertz Launcher")
        root.geometry("960x720")
        root.minsize(960, 720)
        root.configure(bg=BG)

        side = tk.Frame(root, bg=SIDE, width=190, padx=14, pady=18)
        side.pack(side="left", fill="y")
        side.pack_propagate(False)
        self.label(side, "Hertz Launcher", 14, bg=SIDE).pack(anchor="w", pady=(0, 18))
        self.nav = {}
        for name, icon, command in [("Home", "\u2302", self.home), ("Mods", "\u2726", self.mods),
                                    ("Servers", "\u2630", self.servers),
                                    ("Screenshots", "\u25a3", self.screenshots),
                                    ("Settings", "\u2699", self.settings)]:
            self.nav[name] = self.button(side, f"{icon}   {name}", command, SIDE)
            self.nav[name].pack(fill="x", pady=2)
        self.mark("Home")
        self.login_btn = self.button(side, "Sign in", self.sign_in, CARD)
        self.login_btn.pack(side="bottom", fill="x")
        self.who = self.label(side, "Not signed in", 10, MUTED, SIDE)
        self.who.pack(side="bottom", anchor="w", pady=6)
        self.head = tk.Label(side, bg=SIDE)
        self.head.pack(side="bottom", anchor="w")
        self.sky = tk.Canvas(side, bg=SIDE, highlightthickness=0, height=10)
        self.sky.pack(fill="both", expand=True, pady=8)
        self.flakes = [[random.randrange(160), random.randrange(400), random.uniform(1, 2.5)]
                       for _ in range(30)]
        self.snow()

        self.overlay = None
        self.main = main = tk.Frame(root, bg=BG, padx=24, pady=18)
        main.pack(side="left", fill="both", expand=True)
        top = tk.Frame(main, bg=BG)
        top.pack(fill="x")
        self.label(top, "Your instances", 20).pack(side="left")
        self.button(top, "+ New instance", self.new_instance, LIT, SIDE).pack(side="right")
        self.label(main, "Each one has its own mods and worlds.", 10, MUTED).pack(anchor="w")

        self.status = self.label(main, "Loading versions", 10, MUTED)
        self.status.pack(side="bottom", anchor="w")
        self.wave = tk.Canvas(main, height=50, bg=BG, highlightthickness=0)
        self.wave.pack(side="bottom", fill="x")
        self.wave.bind("<Configure>", lambda e: self.draw_wave())
        self.animate_wave()
        self.grid = tk.Frame(main, bg=BG)
        self.grid.pack(fill="both", expand=True, pady=14)
        self.show_cards()
        self.background(self.startup)
        self.check_updates(tell=False)

    def discord(self):
        """Keep the Discord status current. Does nothing if Discord is closed."""
        try:
            from pypresence import Presence
        except ImportError:
            return
        asyncio.set_event_loop(asyncio.new_event_loop())
        rpc, shown, since = None, None, 0
        while True:
            try:
                if not self.config.get("discord", True):
                    if rpc:
                        rpc.close()
                    rpc, shown = None, None
                else:
                    if rpc is None:
                        rpc = Presence(DISCORD_ID)
                        rpc.connect()
                        shown = None
                    if shown != self.activity or time.time() - since > 60:
                        start = int(time.time()) if shown != self.activity else None
                        shown, since = self.activity, time.time()
                        began = start or getattr(self, "began", int(since))
                        self.began = began
                        rpc.update(details=shown, start=began, large_image="hertz")
            except Exception:
                rpc, shown = None, None  # try again shortly
            time.sleep(5)

    def label(self, parent, text, size=11, color=FG, bg=BG):
        return tk.Label(parent, text=text, bg=bg, fg=color,
                        font=("Segoe UI", size, "bold" if size > 11 else "normal"))

    def button(self, parent, text, command, color, fg=FG):
        return RoundButton(parent, text, command, color, fg)

    def mark(self, page):
        for name, button in self.nav.items():
            button.marked = name == page
            button.color = CARD if name == page else SIDE
            button.draw()

    def banner(self, canvas, item, color):
        path = HOME / "instances" / str(item["id"]) / "banner.png"
        if path.exists():
            try:
                from PIL import Image, ImageOps, ImageTk
                photo = ImageTk.PhotoImage(ImageOps.fit(Image.open(path).convert("RGB"), (212, 72)))
                canvas.photo = photo  # keep a reference or Tkinter drops the picture
                canvas.create_image(8, 8, image=photo, anchor="nw")
                return
            except Exception:
                pass
        rounded(canvas, 8, 8, 220, 80, color)
        for n, h in enumerate([8, 16, 26, 12, 26, 16, 8]):
            canvas.create_line(78 + n * 12, 44 - h, 78 + n * 12, 44 + h, width=6,
                               fill="#f1eefc", capstyle="round")

    def show_cards(self):
        for child in self.grid.winfo_children():
            child.destroy()
        items = self.config.get("instances", [])
        if not items:
            self.label(self.grid, "No instances yet. Press + New instance.", 11, MUTED).grid()
            return
        last = next((i for i in items if i["id"] == self.config.get("last")), items[-1])
        hero = tk.Canvas(self.grid, width=702, height=76, bg=BG, highlightthickness=0)
        hero.grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 10))
        rounded(hero, 0, 0, 702, 76, CARD, 18)
        hero.create_text(20, 26, anchor="w", text="Continue playing", fill=MUTED, font=("Segoe UI", 9))
        hero.create_text(20, 50, anchor="w", text=last["name"], fill=FG, font=("Segoe UI", 15, "bold"))
        hero.create_window(682, 38, anchor="e",
                           window=self.button(hero, "     Play     ", lambda: self.play(last), LIT, SIDE))
        for i, item in enumerate(items[:6]):
            card = tk.Canvas(self.grid, width=228, height=178, bg=BG, highlightthickness=1,
                             highlightbackground=BG)
            card.grid(row=i // 3 + 1, column=i % 3, padx=(0, 9), pady=(0, 9))
            rounded(card, 0, 0, 228, 178, CARD, 18)
            self.banner(card, item, BANNERS[i % 3])
            kind = "Fabric" if item["fabric"] else "Vanilla"
            card.create_text(14, 98, anchor="w", text=item["name"], fill=FG, font=("Segoe UI", 12, "bold"))
            card.create_text(14, 118, anchor="w", fill=MUTED, font=("Segoe UI", 9),
                             text=f"{item['version']} {kind}, {item.get('seconds', 0) / 3600:.1f} h played")
            row = tk.Frame(card, bg=CARD)
            self.button(row, "Play", lambda x=item: self.play(x), LIT, SIDE).pack(
                side="left", fill="x", expand=True)
            self.button(row, "Share", lambda x=item: self.share(x), DIM).pack(side="left", padx=6)
            self.button(row, "Edit", lambda x=item: self.edit(x), DIM).pack(side="left")
            card.create_window(14, 150, anchor="w", window=row, width=200)
            card.bind("<Enter>", lambda e: e.widget.config(highlightbackground=LIT))
            card.bind("<Leave>", lambda e: e.widget.config(highlightbackground=BG))

    def new_instance(self):
        if not self.versions:
            return self.say("Versions are still loading")
        if len(self.config.get("instances", [])) >= 6:
            return self.say("You can have up to 6 instances")
        box = tk.Toplevel(self.root, bg=BG, padx=20, pady=16)
        box.title("New instance")
        box.grab_set()
        self.label(box, "New instance", 16).pack(anchor="w", pady=(0, 8))
        choice = tk.StringVar(value="default")
        for key, title, text in [
                ("default", "Hertz default", "Fabric on the newest Minecraft it supports."),
                ("pvp", "PvP", "Fabric with performance mods for smoother fights."),
                ("code", "From a code", "Paste a code a friend shared."),
                ("empty", "Empty", "Pick the version and mod loader yourself."),
                ("pack", "From a modpack", "Open a Modrinth .mrpack file.")]:
            tk.Radiobutton(box, text=f"{title}\n{text}", variable=choice, value=key, bg=CARD,
                           fg=FG, selectcolor=SIDE, activebackground=DIM, activeforeground=FG,
                           justify="left", anchor="w", width=44, padx=10, pady=8,
                           font=("Segoe UI", 10)).pack(fill="x", pady=3)
        self.label(box, "Name").pack(anchor="w", pady=(8, 0))
        name = ttk.Entry(box)
        name.pack(fill="x")
        extra = tk.Frame(box, bg=BG)
        extra.pack(fill="x", pady=8)
        code = ttk.Entry(extra)
        version = ttk.Combobox(extra, values=self.versions, state="readonly")
        version.set(self.versions[0])
        fabric = tk.BooleanVar()
        check = ttk.Checkbutton(extra, text="Use Fabric (for mods)", variable=fabric)
        hint = self.label(extra, "Paste the code here:", 10, MUTED)

        def refresh(*_):
            for widget in (hint, code, version, check):
                widget.pack_forget()
            shown = {"code": (hint, code), "empty": (version, check)}.get(choice.get(), ())
            for widget in shown:
                widget.pack(fill="x", pady=2)
        choice.trace_add("write", refresh)

        def create():
            kind = choice.get()
            try:
                if kind == "code":
                    item = read_code(code.get(), self.config["hertz_id"])
                    if item["version"] not in self.versions:
                        raise ValueError
                elif kind == "pack":
                    path = filedialog.askopenfilename(parent=box, filetypes=[("Modpack", "*.mrpack")])
                    if not path:
                        return
                    info = mll.mrpack.get_mrpack_information(path)
                    item = {"name": info["name"][:24], "version": info["minecraftVersion"],
                            "fabric": False, "pack": path}
                elif kind == "empty":
                    item = {"name": f"Minecraft {version.get()}", "version": version.get(),
                            "fabric": fabric.get()}
                elif kind == "pvp":
                    item = {"name": "PvP", "version": self.fabric_version, "fabric": True,
                            "pvp": True, "setup": True}
                else:
                    item = {"name": "Hertz", "version": self.fabric_version, "fabric": True}
            except Exception:
                return messagebox.showerror("Hertz Launcher", "That code or file didn't work.", parent=box)
            item["name"] = name.get().strip()[:24] or item["name"]
            item["id"] = self.config.get("next_id", 1)
            self.config["next_id"] = item["id"] + 1
            self.config.setdefault("instances", []).append(item)
            save_config(self.config)
            box.destroy()
            self.show_cards()

        row = tk.Frame(box, bg=BG)
        row.pack(fill="x")
        self.button(row, "Create", create, LIT, SIDE).pack(side="right")
        self.button(row, "Cancel", box.destroy, BG).pack(side="right", padx=8)

    def share(self, item):
        if "pack" in item:
            return self.say("Share the .mrpack file for modpack instances")
        name = simpledialog.askstring(
            "Share", "Your code: HERTZ- then 3 to 16 letters or numbers.\n"
            "Use the same code again to update it.", parent=self.root,
            initialvalue=item.get("code", "HERTZ-"))
        if not name:
            return
        name = name.strip().upper()
        if not re.fullmatch("HERTZ-[A-Z0-9]{3,16}", name):
            return messagebox.showerror("Hertz Launcher", "Use HERTZ- followed by 3 to 16 letters or numbers.")
        if "owner_key" not in self.config:
            self.store("owner_key", secrets.token_hex(32))  # proves the code is yours
        try:
            saved = online("save_code", p_code=name, p_secret=self.config["owner_key"],
                           p_data=pack_data(item))
        except Exception as error:
            return messagebox.showerror("Hertz Launcher", f"Couldn't save the code: {error}")
        if not saved:
            return messagebox.showerror("Hertz Launcher", "That code is taken, or you already have 6 codes.")
        item["code"] = name
        save_config(self.config)
        self.root.clipboard_clear()
        self.root.clipboard_append(name)
        messagebox.showinfo("Code saved", f"{name} is copied. Send it to a friend.")

    def edit(self, item):
        box = tk.Toplevel(self.root, bg=BG, padx=20, pady=16)
        box.title("Edit instance")
        box.grab_set()
        self.label(box, "Name").pack(anchor="w")
        name = ttk.Entry(box, width=34)
        name.insert(0, item["name"])
        name.pack(fill="x")
        version = ttk.Combobox(box, values=self.versions, state="readonly")
        version.set(item["version"])
        fabric = tk.BooleanVar(value=item["fabric"])
        if "pack" not in item:
            self.label(box, "Version (old mods may stop working)").pack(anchor="w", pady=(8, 0))
            version.pack(fill="x")
            ttk.Checkbutton(box, text="Use Fabric", variable=fabric).pack(anchor="w", pady=6)

        def save():
            item.update(name=name.get().strip()[:24] or item["name"],
                        version=version.get(), fabric=fabric.get())
            save_config(self.config)
            box.destroy()
            self.show_cards()

        def delete():
            if messagebox.askyesno("Delete", "Remove this card? Its worlds stay on disk.", parent=box):
                self.config["instances"].remove(item)
                save_config(self.config)
                box.destroy()
                self.show_cards()

        self.button(box, "Open mods folder", lambda: self.open_folder(mod_folder(item)),
                    DIM).pack(fill="x", pady=(8, 2))
        folder = HOME / "instances" / str(item["id"])

        def choose():
            path = filedialog.askopenfilename(parent=box, filetypes=[("Pictures", "*.png *.jpg *.jpeg")])
            if not path:
                return
            try:
                from PIL import Image
                folder.mkdir(parents=True, exist_ok=True)
                Image.open(path).convert("RGB").save(folder / "background.png")
                messagebox.showinfo("Hertz Launcher", "Background set. It shows next time you play.", parent=box)
            except Exception as error:
                messagebox.showerror("Hertz Launcher", str(error), parent=box)

        def reset():
            (folder / "background.png").unlink(missing_ok=True)
            messagebox.showinfo("Hertz Launcher", "Default background restored.", parent=box)

        def picture():
            path = filedialog.askopenfilename(parent=box, filetypes=[("Pictures", "*.png *.jpg *.jpeg")])
            if not path:
                return
            try:
                from PIL import Image
                folder.mkdir(parents=True, exist_ok=True)
                Image.open(path).convert("RGB").save(folder / "banner.png")
                self.show_cards()
            except Exception as error:
                messagebox.showerror("Hertz Launcher", str(error), parent=box)

        self.button(box, "Manage mods", lambda: self.manage_mods(item), DIM).pack(fill="x", pady=2)
        self.button(box, "Back up worlds", lambda: self.backup(item), DIM).pack(fill="x", pady=2)
        self.button(box, "Choose card picture", picture, DIM).pack(fill="x", pady=2)
        self.button(box, "Choose Minecraft background", choose, DIM).pack(fill="x", pady=2)
        self.button(box, "Use default background", reset, BG).pack(fill="x")
        self.button(box, "Save", save, LIT, SIDE).pack(fill="x", pady=2)
        self.button(box, "Delete instance", delete, BG).pack(fill="x")

    def page(self, title):
        self.home()
        self.mark(title)
        page = self.overlay = tk.Frame(self.main, bg=BG, padx=24, pady=18)
        page.place(x=-24, y=-18, relwidth=1, relheight=1, width=48, height=36)
        self.label(page, title, 20).pack(anchor="w", pady=(0, 8))
        return page

    def picker(self, parent, items):
        box = ttk.Combobox(parent, values=[i["name"] for i in items], state="readonly")
        if items:
            box.current(0)
        box.pack(fill="x", pady=(0, 8))
        return box

    def quiet(self, job):
        def run():
            try:
                job()
            except Exception as error:
                self.ui(messagebox.showerror, "Hertz Launcher", str(error))
        threading.Thread(target=run, daemon=True).start()

    def mods(self):
        page = self.page("Mods")
        items = [i for i in self.config.get("instances", []) if i["fabric"]]
        if not items:
            return self.label(page, "Make a Fabric instance first.", 11, MUTED).pack(anchor="w")
        pick = self.picker(page, items)
        query = ttk.Entry(page)
        query.pack(fill="x")
        results = tk.Frame(page, bg=BG)

        def show(hits):
            if not results.winfo_exists():
                return
            for child in results.winfo_children():
                child.destroy()
            for hit in hits:
                item = items[pick.current()]
                row = self.row(results, hit["title"], hit["description"][:70])
                self.button(row, "Add", lambda p=hit["project_id"], i=item: self.quiet(
                    lambda: (add_mod(p, i, self.say), self.say("Mod added"),
                             self.ui(messagebox.showinfo, "Hertz Launcher", "Mod added"))),
                    LIT, SIDE).pack(side="right")

        def search(*_):
            version = items[pick.current()]["version"]
            text = query.get()
            facets = json.dumps([["project_type:mod"], ["categories:fabric"], [f"versions:{version}"]])
            self.quiet(lambda: self.ui(show, get_json(
                f"{API}/search", query=text, facets=facets, limit=6)["hits"]))

        query.bind("<Return>", search)
        pick.bind("<<ComboboxSelected>>", search)
        self.button(page, "Search Modrinth", search, DIM).pack(anchor="w", pady=6)
        results.pack(fill="x")
        search()

    def servers(self):
        page = self.page("Servers")
        items = self.config.get("instances", [])
        self.label(page, "Join with this instance:", 10, MUTED).pack(anchor="w")
        pick = self.picker(page, items)
        address = ttk.Entry(page)
        address.pack(fill="x")

        def add():
            text = address.get().strip()
            if text:
                self.store("servers", (self.config.get("servers", []) + [text])[-6:])
                self.servers()

        def remove(server):
            self.store("servers", [x for x in self.config["servers"] if x != server])
            self.servers()

        self.button(page, "Save server address", add, DIM).pack(anchor="w", pady=6)
        for server in self.config.get("servers", []):
            row = self.row(page, server, "Saved server")
            self.button(row, "Remove", lambda x=server: remove(x), DIM).pack(side="right", padx=(8, 0))
            if items:
                self.button(row, "Join", lambda x=server: (
                    self.home(), self.play(items[pick.current()], x)), LIT, SIDE).pack(side="right")

    def animate_wave(self):
        if not self.activity.startswith("Playing"):
            self.draw_wave()
        self.root.after(50, self.animate_wave)

    def check_updates(self, tell=True):
        def offer(code, new):
            if not messagebox.askyesno("Update", f"Hertz {new} is out. Install it now?"):
                return
            if getattr(sys, "frozen", False):  # the .exe can't rewrite itself
                return webbrowser.open("https://github.com/nuttybuddy016-cloud/hertz-launcher/releases/latest")
            here = Path(__file__)
            shutil.copy(here, here.with_suffix(".bak"))
            here.write_bytes(code)
            messagebox.showinfo("Hertz Launcher", "Updated. Close and open Hertz to finish.")

        def job():
            reply = requests.get(UPDATE_URL, timeout=20)
            found = re.search(r'^VERSION = "([0-9.]+)"', reply.text, re.M)
            if reply.ok and found and numbers(found[1]) > numbers(VERSION):
                compile(reply.content, "update", "exec")  # refuse a broken download
                self.ui(offer, reply.content, found[1])
            elif tell:
                self.ui(messagebox.showinfo, "Hertz Launcher", "No update found.")
        self.quiet(job)

    def manage_mods(self, item):
        box = tk.Toplevel(self.root, bg=BG, padx=16, pady=12)
        box.title(f"Mods in {item['name']}")
        folder = mod_folder(item)
        rows = tk.Frame(box, bg=BG)
        rows.pack(fill="both")

        def fill():
            if not rows.winfo_exists():
                return
            for child in rows.winfo_children():
                child.destroy()
            files = sorted(folder.glob("*.jar*"))
            if not files:
                self.label(rows, "No mods yet. Add some from the Mods page.", 10, MUTED).pack()
            for path in files[:14]:
                on = path.suffix == ".jar"
                row = tk.Frame(rows, bg=CARD, padx=8, pady=2)
                row.pack(fill="x", pady=1)
                self.label(row, path.name.split(".jar")[0][:40], 10, bg=CARD).pack(side="left")
                self.button(row, "On" if on else "Off", lambda p=path: toggle(p),
                            LIT if on else DIM, SIDE if on else FG).pack(side="right", padx=(10, 0))
            if len(files) > 14:
                self.label(rows, f"{len(files) - 14} more in the mods folder", 9, MUTED).pack()

        def toggle(path):
            if self.busy:
                return
            path.rename(path.with_suffix("") if path.suffix == ".disabled"
                        else path.with_name(path.name + ".disabled"))
            fill()

        def update():
            if self.busy:
                return messagebox.showinfo("Hertz Launcher", "Close Minecraft first.", parent=box)

            def job():
                old = {hashlib.sha1(p.read_bytes()).hexdigest(): p for p in folder.glob("*.jar")}
                reply = requests.post(MODRINTH + "/update", headers=AGENT, timeout=30, json={
                    "hashes": list(old), "algorithm": "sha1", "loaders": ["fabric"],
                    "game_versions": [item["version"]]})
                reply.raise_for_status()
                count = 0
                for sha, found in reply.json().items():
                    file = next((f for f in found["files"] if f["primary"]), found["files"][0])
                    if file["hashes"]["sha1"] == sha:
                        continue
                    data = requests.get(file["url"], headers=AGENT, timeout=120).content
                    if hashlib.sha1(data).hexdigest() != file["hashes"]["sha1"]:
                        continue
                    old[sha].unlink()
                    (folder / Path(file["filename"]).name).write_bytes(data)
                    count += 1
                self.ui(fill)
                self.ui(messagebox.showinfo, "Hertz Launcher", f"Updated {count} mods.")
            self.quiet(job)

        self.button(box, "Update all", update, LIT, SIDE).pack(fill="x", pady=(10, 0))
        fill()

    def backup(self, item):
        saves = HOME / "instances" / str(item["id"]) / "saves"
        if self.busy or not saves.is_dir():
            return messagebox.showinfo("Hertz Launcher", "Close Minecraft first, and make sure "
                                       "this instance has a world.")

        def job():
            (HOME / "backups").mkdir(parents=True, exist_ok=True)
            name = f"worlds-{item['id']}-{time.strftime('%Y%m%d-%H%M%S')}"
            shutil.make_archive(str(HOME / "backups" / name), "zip", saves)
            self.ui(messagebox.showinfo, "Hertz Launcher", "Worlds backed up.")
            self.ui(self.open_folder, HOME / "backups")
        self.quiet(job)

    def screenshots(self):
        page = self.page("Screenshots")
        shots = sorted((HOME / "instances").glob("*/screenshots/*.png"),
                       key=os.path.getmtime, reverse=True)[:9]
        if not shots:
            return self.label(page, "No screenshots yet. Press F2 in Minecraft.", 11, MUTED).pack(anchor="w")
        from PIL import Image, ImageOps, ImageTk
        grid = tk.Frame(page, bg=BG)
        grid.pack(anchor="w")
        for n, path in enumerate(shots):
            photo = ImageTk.PhotoImage(ImageOps.fit(Image.open(path), (216, 122)))
            shot = tk.Label(grid, image=photo, bg=CARD, cursor="hand2")
            shot.photo = photo
            shot.grid(row=n // 3, column=n % 3, padx=4, pady=4)
            shot.bind("<Button-1>", lambda e, p=path: os.startfile(p))

    def crash_help(self, folder):
        log = folder / "logs" / "latest.log"
        text = log.read_text(errors="replace") if log.exists() else ""
        tip = next((advice for key, advice in CRASHES if key in text),
                   "No common cause found. Check the log for the first error.")
        if messagebox.askyesno("Minecraft crashed", f"{tip}\n\nOpen the log folder?"):
            self.open_folder(folder / "logs")

    def snow(self):
        if self.activity.startswith("Playing"):
            return self.root.after(1000, self.snow)
        self.sky.delete("all")
        if self.config.get("snow", True):
            height = max(self.sky.winfo_height(), 10)
            for flake in self.flakes:
                flake[1] = (flake[1] + flake[2]) % height
                x, y, r = flake
                self.sky.create_oval(x, y, x + r * 2, y + r * 2, fill=MUTED, outline="")
        self.root.after(80, self.snow)

    def show_head(self, account):
        try:
            from PIL import Image, ImageTk
            url = account["skins"][0]["url"].replace("http://", "https://")
            data = requests.get(url, timeout=30).content
            skin = Image.open(io.BytesIO(data)).convert("RGBA")
            face = skin.crop((8, 8, 16, 16))
            face.alpha_composite(skin.crop((40, 8, 48, 16)))
            face = face.resize((48, 48), Image.NEAREST)

            def put():
                self.photo = ImageTk.PhotoImage(face)
                self.head.config(image=self.photo)
            self.ui(put)
        except Exception:
            pass  # the head is only decoration

    def home(self):
        if self.overlay:
            self.overlay.destroy()
            self.overlay = None
        self.mark("Home")

    def settings(self, tab="General"):
        page = self.page("Settings")
        tabs = tk.Frame(page, bg=BG)
        tabs.pack(fill="x", pady=10)
        for name in ("General", "Look", "New instances"):
            self.button(tabs, name, lambda n=name: self.settings(n),
                        CARD if name == tab else BG).pack(side="left", padx=(0, 4))
        if tab == "General":
            self.toggle(self.row(page, "Sign in automatically",
                                 "Sign in to your last account next time."), "auto_login", True)
            self.toggle(self.row(page, "Discord activity",
                                 "Show when you're idling or playing."), "discord", True)
            row = self.row(page, "Your Hertz ID", self.config["hertz_id"])
            self.button(row, "Copy", lambda: (self.root.clipboard_clear(), self.root.clipboard_append(
                self.config["hertz_id"])), DIM).pack(side="right")
            row = self.row(page, f"Hertz {VERSION}", "Get the newest version from GitHub.")
            self.button(row, "Check for updates", self.check_updates, DIM).pack(side="right")
            row = self.row(page, "Something not working?", "The log has status and error messages.")
            self.button(row, "Copy log", self.copy_log, LIT, SIDE).pack(side="right")
            self.button(row, "Open folder", lambda: self.open_folder(HOME), DIM).pack(side="right", padx=8)
        elif tab == "Look":
            row = self.row(page, "Theme", "Applies the next time you open Hertz.")
            self.choice(row, "theme", ["Dark", "Light"], "Dark")
            self.toggle(self.row(page, "Holiday snow", "Snow in the sidebar."), "snow", True)
        else:
            row = self.row(page, "Memory", "How much Minecraft may use.")
            self.choice(row, "ram", [2, 3, 4, 6, 8, 12, 16], 4)
            row = self.row(page, "Game window", "Starting size of Minecraft.")
            self.choice(row, "window", ["854x480", "1280x720", "1600x900", "1920x1080"], "854x480")
            row = self.row(page, "Instance folder", str(HOME / "instances"))
            self.button(row, "Open folder", lambda: self.open_folder(HOME / "instances"),
                        DIM).pack(side="right")

    def row(self, parent, title, text):
        row = tk.Frame(parent, bg=CARD, padx=16, pady=10)
        row.pack(fill="x", pady=(0, 2))
        words = tk.Frame(row, bg=CARD)
        words.pack(side="left")
        self.label(words, title, 11, bg=CARD).pack(anchor="w")
        self.label(words, text, 9, MUTED, CARD).pack(anchor="w")
        return row

    def store(self, key, value):
        self.config[key] = value
        save_config(self.config)

    def choice(self, row, key, values, default):
        box = ttk.Combobox(row, values=values, state="readonly", width=12)
        box.set(self.config.get(key, default))
        box.pack(side="right")
        box.bind("<<ComboboxSelected>>", lambda e: self.store(
            key, int(box.get()) if key == "ram" else box.get()))

    def toggle(self, row, key, default):
        def flip():
            self.store(key, not self.config.get(key, default))
            button.config(text="On" if self.config[key] else "Off",
                          bg=LIT if self.config[key] else DIM)
        on = self.config.get(key, default)
        button = self.button(row, "On" if on else "Off", flip, LIT if on else DIM)
        button.pack(side="right")

    def open_folder(self, folder):
        folder.mkdir(parents=True, exist_ok=True)
        os.startfile(folder)

    def copy_log(self):
        self.root.clipboard_clear()
        self.root.clipboard_append(LOG.read_text(errors="replace")[-4000:] if LOG.exists() else "Log is empty")
        messagebox.showinfo("Hertz Launcher", "Log copied. Check it for personal details before sharing.")

    def draw_wave(self):
        self.wave.delete("all")
        width = self.wave.winfo_width()
        done = width * self.progress / max(self.maximum, 1)
        for x in range(2, width, 8):
            t = time.time()
            h = 3 + 20 * abs(math.sin(x / 23 - t * 3) * math.cos(x / 61 + t))
            self.wave.create_line(x, 25 - h, x, 25 + h, width=4, fill=LIT if x <= done else DIM)

    def ui(self, func, *args):
        self.root.after(0, func, *args)  # Tkinter is only safe on the main thread

    def say(self, text):
        HOME.mkdir(parents=True, exist_ok=True)
        with LOG.open("a", encoding="utf-8") as file:
            file.write(f"{text}\n")
        self.ui(lambda: self.status.config(text=text))

    def background(self, job):
        def run():
            try:
                job()
            except mll.exceptions.AzureAppNotPermitted:
                self.fail("Your Azure app isn't approved for the Minecraft API yet.")
            except Exception as e:
                self.fail(str(e) or type(e).__name__)
        threading.Thread(target=run, daemon=True).start()

    def fail(self, message):
        self.activity = IDLE
        self.say(message)
        self.ui(messagebox.showerror, "Hertz Launcher", message)
        self.ui(self.ready)

    def ready(self):
        self.busy = False
        self.login_btn.config(state="normal")

    def signed_in(self, account):
        self.account = account
        self.config["refresh_token"] = account["refresh_token"]
        save_config(self.config)
        self.ui(lambda: self.who.config(text=account["name"]))
        self.ui(self.ready)
        self.quiet(lambda: self.show_head(account))

    def startup(self):
        self.versions = [v["id"] for v in mll.utils.get_version_list() if v["type"] == "release"]
        fabric = mll.mod_loader.get_mod_loader("fabric")
        self.fabric_version = fabric.get_minecraft_versions(True)[0]
        token = self.config.get("refresh_token")
        if token and self.config.get("auto_login", True):
            self.say("Signing you in")
            self.signed_in(mll.microsoft_account.complete_refresh(CLIENT_ID, None, None, token))
        self.say("Ready")

    def sign_in(self):
        self.login_btn.config(state="disabled")
        self.say("Finish signing in using your browser")

        def job():
            self.signed_in(browser_login())
            self.say("Ready")
        self.background(job)

    def play(self, item, server=None):
        if self.busy:
            return self.say("Something is already running")
        if not self.account:
            return self.say("Sign in first")
        self.busy = True
        self.store("last", item["id"])
        self.show_cards()
        folder = HOME / "instances" / str(item["id"])
        ram = self.config.get("ram", 4)

        def set_progress(value):
            self.progress = value
            self.ui(self.draw_wave)

        def job():
            folder.mkdir(parents=True, exist_ok=True)
            callback = {"setStatus": self.say, "setProgress": set_progress,
                        "setMax": lambda m: setattr(self, "maximum", m)}
            version = item["version"]
            if "pack" in item:
                if "installed" not in item:
                    mll.mrpack.install_mrpack(item["pack"], GAME_DIR, modpack_directory=folder,
                                              callback=callback)
                    item["installed"] = mll.mrpack.get_mrpack_launch_version(item["pack"])
                    save_config(self.config)
                version = item["installed"]
            else:
                mll.install.install_minecraft_version(version, GAME_DIR, callback=callback)
                if item["fabric"]:
                    loader = mll.mod_loader.get_mod_loader("fabric")
                    version = loader.install(version, GAME_DIR, callback=callback)
                download_mods(item, self.say)
                if item.get("setup"):
                    for slug in PVP_MODS:
                        try:
                            add_mod(slug, item, self.say)
                        except ValueError as error:
                            self.say(f"Skipped {slug}: {error}")
                    del item["setup"]
                    save_config(self.config)
                if item.pop("mods", None):
                    save_config(self.config)
            apply_background(folder, item["version"])
            options = {
                "username": self.account["name"], "uuid": self.account["id"],
                "token": self.account["access_token"], "jvmArguments": [f"-Xmx{ram}G", f"-Xms{ram}G"] + (PVP_JAVA if item.get("pvp") else []),
                "launcherName": "HertzLauncher", "gameDirectory": str(folder),
            }
            width, height = self.config.get("window", "854x480").split("x")
            options.update(customResolution=True, resolutionWidth=width, resolutionHeight=height)
            if server:
                options["quickPlayMultiplayer"] = server
            cmd = mll.command.get_minecraft_command(version, GAME_DIR, options)
            self.say("Minecraft is running")
            self.ui(self.root.iconify)
            self.activity = f"Playing Minecraft {item['version']}"
            began = time.time()
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            code = subprocess.run(cmd, cwd=folder, creationflags=flags).returncode
            self.activity = IDLE
            self.ui(self.root.deiconify)
            item["seconds"] = item.get("seconds", 0) + time.time() - began
            save_config(self.config)
            self.ui(self.show_cards)
            self.say("Ready" if code == 0 else f"Minecraft exited with error code {code}")
            if code != 0:
                self.ui(self.crash_help, folder)
            self.ui(self.ready)
        self.background(job)


def make_shortcut():
    """Put the .exe on the desktop the first time it runs from a new place."""
    config = load_config()
    if not getattr(sys, "frozen", False) or config.get("shortcut") == sys.executable:
        return
    exe = sys.executable.replace("'", "''")
    script = ("$s=(New-Object -ComObject WScript.Shell).CreateShortcut("
              "[Environment]::GetFolderPath('Desktop')+'\\Hertz Launcher.lnk');"
              f"$s.TargetPath='{exe}';$s.Arguments='';$s.IconLocation='{exe},0';$s.Save()")
    done = subprocess.run(["powershell", "-NoProfile", "-Command", script],
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if done.returncode == 0:
        config["shortcut"] = sys.executable
        save_config(config)


if __name__ == "__main__":
    make_shortcut()
    window = tk.Tk()
    Launcher(window)
    window.mainloop()
