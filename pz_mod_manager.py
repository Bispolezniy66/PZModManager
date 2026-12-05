#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
PZ Mod Manager — менеджер модов для Project Zomboid (дизайн в стиле DSX).

Возможности:
  * Автоопыт путей Steam и Project Zomboid.
  * Сканирование модов из Steam Workshop и локальной папки mods.
  * Профили (сборки модов) с порядком загрузки — переключение без запуска игры.
  * Коллекции: импорт из Steam Workshop и собственные коллекции, сохраняются отдельно.
  * Применение профиля: symlink/копия модов в активную папку игры с нумерацией
    порядка загрузки, чтобы порядок был строгим.
  * Запуск игры (через Steam или напрямую).
  * Подгрузка названий модов со страниц Steam Workshop с кэшем.
"""

import os
import sys
import json
import re
import shutil
import subprocess
import urllib.request
import urllib.error
import threading
import time
import webbrowser
from pathlib import Path
from datetime import datetime

import tkinter as tk
from tkinter import ttk, messagebox, filedialog, simpledialog

# ---------------------------------------------------------------- константы
PZ_APPID = "108600"  # Steam AppID Project Zomboid

APP_NAME = "PZ Mod Manager"
BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
PROFILES_FILE = DATA_DIR / "profiles.json"
COLLECTIONS_FILE = DATA_DIR / "collections.json"
SETTINGS_FILE = DATA_DIR / "settings.json"
WORKSHOP_NAMES_CACHE_FILE = DATA_DIR / "workshop_names_cache.json"

# ---------------------------------------------------------------- цвета (DSX тёмная тема)
COLOR_BG_DARK      = "#1a1a1e"   # главный фон
COLOR_BG_SIDEBAR   = "#161619"   # боковая панель
COLOR_BG_PANEL     = "#23232a"   # панели / карточки
COLOR_BG_INPUT     = "#2a2a33"   # поля ввода
COLOR_FG_TEXT      = "#e0e0e0"   # основной текст
COLOR_FG_MUTED     = "#9494a0"   # вторичный текст
COLOR_ACCENT       = "#7c3aed"   # фиолетовый акцент (DSX)
COLOR_ACCENT_HOVER = "#8b5cf6"
COLOR_SUCCESS      = "#10b981"
COLOR_WARNING      = "#f59e0b"
COLOR_ERROR        = "#ef4444"
COLOR_BORDER       = "#33333c"
COLOR_HOVER        = "#2d2d36"


# ---------------------------------------------------------------- утилиты
def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def safe_json_load(path: Path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def safe_json_save(path: Path, data) -> bool:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        return True
    except Exception as e:
        print("save error", path, e)
        return False


def _read_text_with_fallbacks(path: Path) -> str:
    """Пытается прочитать файл разными кодировками (как делает игра)."""
    encodings = ["utf-8-sig", "utf-8", "cp1251", "latin-1"]
    for enc in encodings:
        try:
            return path.read_text(encoding=enc)
        except Exception:
            continue
    return ""


def _find_mod_info(folder: Path) -> Path | None:
    """Ищет mod.info в папке мода. Сначала корень, потом рекурсивно (как в игре)."""
    info = folder / "mod.info"
    if info.exists():
        return info
    # Иногда мод лежит в подпапке workshop_ID/mod_folder/mod.info
    try:
        for cand in folder.rglob("mod.info"):
            return cand
    except Exception:
        pass
    return None


def mod_info_name(folder: Path) -> str:
    """Читает отображаемое имя мода из mod.info (точно как в игре Project Zomboid)."""
    info = _find_mod_info(folder)
    if not info:
        return folder.name
    text = _read_text_with_fallbacks(info)
    if not text:
        return folder.name

    patterns = [
        r'(?:name|title|display_name)\s*[:=]\s*"([^"]+)"',
        r"(?:name|title|display_name)\s*[:=]\s*'([^']+)'",
    ]
    for raw_line in text.splitlines():
        line = raw_line.replace("\r", "").strip()
        if not line or line.startswith("//") or line.startswith("#") or line.startswith("--"):
            continue
        for pat in patterns:
            m = re.search(pat, line, re.IGNORECASE)
            if m:
                val = m.group(1).strip()
                if val:
                    return val

    return folder.name


def mod_info_field(folder: Path, field: str) -> str:
    info = _find_mod_info(folder)
    if not info:
        return ""
    text = _read_text_with_fallbacks(info)
    if not text:
        return ""
    patterns = [
        rf'{re.escape(field)}\s*[:=]\s*"([^"]+)"',
        rf"{re.escape(field)}\s*[:=]\s*'([^']+)'",
    ]
    for raw_line in text.splitlines():
        line = raw_line.replace("\r", "").strip()
        if not line:
            continue
        for pat in patterns:
            m = re.search(pat, line, re.IGNORECASE)
            if m:
                return m.group(1).strip()
    return ""


def _clean_steam_name(name: str) -> str:
    """Убирает мусор из названия, взятого со страницы Steam Workshop."""
    if not name:
        return name
    name = name.strip()
    name = re.sub(r'\s*[:|-]\s*steam\s*workshop\s*$', '', name, flags=re.IGNORECASE).strip()
    name = re.sub(r'^steam\s*workshop\s*[:|-]\s*', '', name, flags=re.IGNORECASE).strip()
    name = re.sub(r'\s*::\s*steam\s*workshop\s*$', '', name, flags=re.IGNORECASE).strip()
    name = re.sub(r'^steam\s*workshop\s*::\s*', '', name, flags=re.IGNORECASE).strip()
    name = re.sub(r'\s+', ' ', name).strip()
    return name


def load_workshop_names_cache() -> dict:
    """Загружает кэш названий модов из Steam Workshop."""
    return safe_json_load(WORKSHOP_NAMES_CACHE_FILE, {})


def save_workshop_names_cache(cache: dict) -> None:
    """Сохраняет кэш названий модов."""
    safe_json_save(WORKSHOP_NAMES_CACHE_FILE, cache)


def fetch_workshop_mod_name(workshop_id: str, cache: dict, save_immediately: bool = True, use_cache: bool = True) -> str | None:
    """Пытается получить название мода со страницы Steam Workshop."""
    if use_cache and workshop_id in cache:
        cached = cache[workshop_id]
        if cached and cached not in (workshop_id, ""):
            return cached
    url = f"https://steamcommunity.com/sharedfiles/filedetails/?id={workshop_id}"
    try:
        req = urllib.request.Request(url, headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        })
        with urllib.request.urlopen(req, timeout=20) as r:
            html = r.read().decode("utf-8", errors="ignore")
        print(f"[Steam fetch] {workshop_id}: HTML length={len(html)}, has_title={'<title>' in html.lower()}")
        if len(html) < 1000:
            print(f"[Steam fetch] {workshop_id}: подозрительно короткий HTML (возможно ошибка/капча)")
            print(f"[Steam fetch] {workshop_id}: HTML start: {html[:300]}")

        patterns = [
            (r'<meta property="og:title"\s+content="([^"]+)"', False),
            (r'<meta property="og:title"\s+content=\'([^\']+)\'', False),
            (r'<title>(.*?)</title>', True),
            (r'<div[^>]+class="[^"]*workshopItemTitle[^"]*"[^>]*>\s*(.*?)\s*</div>', False),
            (r'<div[^>]+id="workshopItemTitle"[^>]*>\s*(.*?)\s*</div>', False),
            (r'<span[^>]+class="[^"]*workshopItemTitle[^"]*"[^>]*>\s*(.*?)\s*</span>', False),
            (r'<div[^>]+data-name="([^"]+)"[^>]*class="[^"]*workshopItem[^"]*"', False),
            (r'var g_workshopItemTitle\s*=\s*"([^"]+)"', False),
            (r'g_workshopItemTitle\s*=\s*"([^"]+)"', False),
            (r'"title"\s*:\s*"([^"]+)"', False),
        ]
        for pat, strip_steam_suffix in patterns:
            m = re.search(pat, html, re.IGNORECASE | re.DOTALL)
            if m:
                name = m.group(1).strip()
                name = re.sub(r'<[^>]+>', '', name).strip()
                name = re.sub(r'\s+', ' ', name).strip()
                if strip_steam_suffix:
                    name = re.sub(r'\s*[-|:]\s*Steam\s*Workshop\s*$', '', name, flags=re.IGNORECASE).strip()
                name = _clean_steam_name(name)
                if name and name.lower() not in ("steam workshop", "workshop", ""):
                    cache[workshop_id] = name
                    if save_immediately:
                        save_workshop_names_cache(cache)
                    print(f"[Steam fetch] {workshop_id} -> '{name}'")
                    return name
        print(f"[Steam fetch] {workshop_id} -> название не найдено в HTML")
    except Exception as e:
        print(f"[Steam fetch] Ошибка для мода {workshop_id}: {e}")
    return None


# ---------------------------------------------------------------- Steam / пути
class SteamPaths:
    """Автоопыт путей Steam, Project Zomboid и пользовательской папки Zomboid."""

    def __init__(self):
        self.steam_path = None
        self.library_folders = []
        self.pz_install = None
        self.workshop_content = None
        self.user_zomboid = None
        self.mods_dir = None
        self.detect()

    def detect(self):
        self.steam_path = self._find_steam_path()
        if self.steam_path:
            self.library_folders = self._read_library_folders(self.steam_path)
        pz_lib = None
        for lib in self.library_folders:
            cand = Path(lib) / "steamapps" / "common" / "ProjectZomboid"
            if cand.exists():
                pz_lib = lib
                self.pz_install = str(cand)
                break
        if not self.pz_install:
            for p in [
                r"C:\Program Files (x86)\Steam\steamapps\common\ProjectZomboid",
                r"C:\Program Files\Steam\steamapps\common\ProjectZomboid",
            ]:
                if Path(p).exists():
                    self.pz_install = p
                    pz_lib = str(Path(p).parents[3])
                    break
        if pz_lib:
            self.workshop_content = str(Path(pz_lib) / "steamapps" / "workshop" / "content" / PZ_APPID)
        else:
            self.workshop_content = ""
        home = Path.home()
        self.user_zomboid = str(home / "Zomboid")
        self.mods_dir = str(home / "Zomboid" / "mods")

    @staticmethod
    def _find_steam_path() -> str | None:
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as k:
                val, _ = winreg.QueryValueEx(k, "SteamPath")
                if val and os.path.exists(val):
                    return val
        except Exception:
            pass
        for p in [r"C:\Program Files (x86)\Steam", r"C:\Program Files\Steam"]:
            if os.path.exists(p):
                return p
        return None

    @staticmethod
    def _read_library_folders(steam_path: str):
        vdf = Path(steam_path) / "steamapps" / "libraryfolders.vdf"
        libs = [steam_path]
        if vdf.exists():
            try:
                text = vdf.read_text(encoding="utf-8", errors="ignore")
                for m in re.finditer(r'"path"\s*"([^"]+)"', text):
                    p = m.group(1).replace("\\\\", "\\")
                    if p and os.path.exists(p):
                        libs.append(p)
            except Exception:
                pass
        seen = set()
        out = []
        for p in libs:
            if p not in seen:
                seen.add(p)
                out.append(p)
        return out


# ---------------------------------------------------------------- сканер модов
class ModScanner:
    def __init__(self, paths: SteamPaths):
        self.paths = paths

    def scan(self):
        """Возвращает список модов: dict с ключами id, name, source, path, desc."""
        mods = {}
        seen_ids = set()
        named_count = 0
        fallback_count = 0

        wc = Path(self.paths.workshop_content) if self.paths.workshop_content else None
        if wc and wc.exists():
            for item_dir in sorted(wc.iterdir()):
                if not item_dir.is_dir():
                    continue
                wid = item_dir.name
                if not re.fullmatch(r"\d+", wid):
                    continue
                mod_id = f"workshop_{wid}"
                name = mod_info_name(item_dir)
                if name == item_dir.name:
                    fallback_count += 1
                else:
                    named_count += 1
                if mod_id in seen_ids:
                    continue
                seen_ids.add(mod_id)
                mods[mod_id] = {
                    "id": mod_id,
                    "name": name,
                    "source": "workshop",
                    "path": str(item_dir),
                    "desc": mod_info_field(item_dir, "description"),
                    "workshop_id": wid,
                    "need_steam_name": (name == item_dir.name),
                }

        mods_dir = Path(self.paths.mods_dir)
        if mods_dir.exists():
            for folder in sorted(mods_dir.iterdir()):
                if not folder.is_dir():
                    continue
                name = mod_info_name(folder)
                if name == folder.name:
                    fallback_count += 1
                else:
                    named_count += 1
                mod_id = f"local_{folder.name}"
                if mod_id in seen_ids:
                    continue
                seen_ids.add(mod_id)
                mods[mod_id] = {
                    "id": mod_id,
                    "name": name,
                    "source": "local",
                    "path": str(folder),
                    "desc": mod_info_field(folder, "description"),
                    "need_steam_name": False,
                }

        print(f"[PZ Mod Manager] Сканирование завершено: {len(mods)} модов, {named_count} с именами, {fallback_count} без имени (папка)")
        self._last_scan_stats = (len(mods), named_count, fallback_count)
        return mods

    def get_workshop_ids_needing_names(self, mods: dict) -> list:
        ids = []
        for mid, mod in mods.items():
            if mod.get("source") == "workshop" and mod.get("need_steam_name"):
                wid = mod.get("workshop_id", "")
                if wid:
                    ids.append(wid)
        return ids


# ---------------------------------------------------------------- коллекции Steam
def fetch_steam_collection_members(collection_id: str):
    url = f"https://steamcommunity.com/sharedfiles/filedetails/?id={collection_id}"
    ids = []
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=20) as r:
            html = r.read().decode("utf-8", errors="ignore")
        found = re.findall(r'sharedfiles/filedetails/\?id=(\d{6,})', html)
        seen = set()
        for fid in found:
            if fid not in seen:
                seen.add(fid)
                ids.append(fid)
    except Exception as e:
        print("collection fetch error:", e)
    return ids


# ---------------------------------------------------------------- тёмная тема ttk
def setup_dark_style(root):
    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except Exception:
        pass

    style.configure(".", background=COLOR_BG_DARK, foreground=COLOR_FG_TEXT,
                    fieldbackground=COLOR_BG_INPUT, bordercolor=COLOR_BORDER,
                    troughcolor=COLOR_BG_PANEL, selectbackground=COLOR_ACCENT,
                    selectforeground=COLOR_FG_TEXT, font=("Segoe UI", 10))

    style.configure("TFrame", background=COLOR_BG_DARK)
    style.configure("Sidebar.TFrame", background=COLOR_BG_SIDEBAR)
    style.configure("Panel.TFrame", background=COLOR_BG_PANEL)
    style.configure("Card.TFrame", background=COLOR_BG_PANEL, relief="flat", borderwidth=0)

    style.configure("TLabel", background=COLOR_BG_DARK, foreground=COLOR_FG_TEXT)
    style.configure("Sidebar.TLabel", background=COLOR_BG_SIDEBAR, foreground=COLOR_FG_TEXT)
    style.configure("PanelTitle.TLabel", background=COLOR_BG_PANEL, foreground=COLOR_FG_TEXT, font=("Segoe UI", 11, "bold"))
    style.configure("Muted.TLabel", background=COLOR_BG_PANEL, foreground=COLOR_FG_MUTED)
    style.configure("Status.TLabel", background=COLOR_BG_DARK, foreground=COLOR_FG_MUTED)

    style.configure("TEntry", fieldbackground=COLOR_BG_INPUT, foreground=COLOR_FG_TEXT,
                    bordercolor=COLOR_BORDER, lightcolor=COLOR_BORDER, darkcolor=COLOR_BORDER,
                    insertcolor=COLOR_FG_TEXT)
    style.map("TEntry", fieldbackground=[("focus", COLOR_BG_INPUT)])

    style.configure("TCombobox", fieldbackground=COLOR_BG_INPUT, foreground=COLOR_FG_TEXT,
                    bordercolor=COLOR_BORDER, background=COLOR_BG_INPUT, arrowcolor=COLOR_FG_TEXT)
    style.map("TCombobox", fieldbackground=[("readonly", COLOR_BG_INPUT)])

    style.configure("Treeview", background=COLOR_BG_PANEL, foreground=COLOR_FG_TEXT,
                    fieldbackground=COLOR_BG_PANEL, bordercolor=COLOR_BORDER,
                    rowheight=28)
    style.map("Treeview", background=[("selected", COLOR_ACCENT)], foreground=[("selected", COLOR_FG_TEXT)])
    style.configure("Treeview.Heading", background=COLOR_BG_INPUT, foreground=COLOR_FG_TEXT,
                    bordercolor=COLOR_BORDER, relief="flat")
    style.map("Treeview.Heading", background=[("active", COLOR_HOVER)])

    style.configure("Horizontal.TScrollbar", background=COLOR_BG_DARK, troughcolor=COLOR_BG_DARK,
                    bordercolor=COLOR_BORDER, arrowcolor=COLOR_FG_MUTED)
    style.configure("Vertical.TScrollbar", background=COLOR_BG_DARK, troughcolor=COLOR_BG_DARK,
                    bordercolor=COLOR_BORDER, arrowcolor=COLOR_FG_MUTED)

    style.configure("TButton", background=COLOR_BG_INPUT, foreground=COLOR_FG_TEXT,
                    bordercolor=COLOR_BORDER, relief="flat", focuscolor=COLOR_ACCENT)
    style.map("TButton",
              background=[("active", COLOR_HOVER), ("pressed", COLOR_ACCENT)],
              foreground=[("active", COLOR_FG_TEXT)])

    style.configure("Accent.TButton", background=COLOR_ACCENT, foreground="#ffffff",
                    bordercolor=COLOR_ACCENT, relief="flat")
    style.map("Accent.TButton",
              background=[("active", COLOR_ACCENT_HOVER), ("pressed", COLOR_ACCENT)],
              foreground=[("active", "#ffffff")])

    style.configure("Sidebar.TButton", background=COLOR_BG_SIDEBAR, foreground=COLOR_FG_TEXT,
                    bordercolor=COLOR_BORDER, relief="flat", anchor="w", padding=(12, 8))
    style.map("Sidebar.TButton",
              background=[("active", COLOR_HOVER), ("selected", COLOR_ACCENT)],
              foreground=[("selected", "#ffffff")])

    style.configure("TNotebook", background=COLOR_BG_DARK, borderwidth=0)
    style.configure("TNotebook.Tab", background=COLOR_BG_PANEL, foreground=COLOR_FG_MUTED,
                    bordercolor=COLOR_BORDER, padding=(16, 8), relief="flat")
    style.map("TNotebook.Tab",
              background=[("selected", COLOR_BG_PANEL)], foreground=[("selected", COLOR_FG_TEXT)])


# ---------------------------------------------------------------- основное приложение
class PZModManager(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(APP_NAME)
        self.geometry("1300x800")
        self.minsize(1000, 700)
        self.configure(bg=COLOR_BG_DARK)

        setup_dark_style(self)

        self.paths = SteamPaths()
        self.settings = safe_json_load(SETTINGS_FILE, {})
        self.profiles = safe_json_load(PROFILES_FILE, [])
        self.collections = safe_json_load(COLLECTIONS_FILE, [])
        self.scanner = ModScanner(self.paths)
        self.all_mods = {}  # id -> mod info
        self.workshop_names_cache = load_workshop_names_cache()
        self.steam_fetch_thread = None
        self.stop_fetch = False

        self.active_profile_id = self.settings.get("active_profile_id")
        self.last_applied_links = self.settings.get("last_applied_links", [])

        self._build_ui()
        self._refresh_paths_label()
        self._refresh_mods_list()
        self._refresh_profiles_list()
        self._refresh_collections_list()
        self._update_profile_detail()

    # ---------------------------------------------------------------- UI (DSX стиль)
    def _build_ui(self):
        # Верхняя строка состояния
        top = ttk.Frame(self, style="Sidebar.TFrame")
        top.pack(fill="x", side="top")
        top.configure(height=56)

        # Логотип / заголовок
        logo_frame = ttk.Frame(top, style="Sidebar.TFrame")
        logo_frame.pack(side="left", fill="y", padx=16, pady=8)
        ttk.Label(logo_frame, text="PZ", font=("Segoe UI", 16, "bold"), foreground="#ffffff",
                  background=COLOR_BG_SIDEBAR).pack(side="left")
        ttk.Label(logo_frame, text="Mod Manager", font=("Segoe UI", 12, "bold"), foreground=COLOR_FG_TEXT,
                  background=COLOR_BG_SIDEBAR).pack(side="left", padx=(6, 0))

        # Пути
        self.lbl_paths = ttk.Label(top, text="", style="Status.TLabel", anchor="w")
        self.lbl_paths.pack(side="left", padx=(40, 0), pady=16)

        # Кнопки справа
        btn_frame = ttk.Frame(top, style="Sidebar.TFrame")
        btn_frame.pack(side="right", padx=16, pady=8)

        ttk.Button(btn_frame, text="Названия из Steam", command=self._fetch_steam_names_async).pack(side="right", padx=4)
        ttk.Button(btn_frame, text="Принуд. обновл.", command=self._fetch_steam_names_force).pack(side="right", padx=4)
        ttk.Button(btn_frame, text="Обновить моды", command=self._refresh_mods_list).pack(side="right", padx=4)
        ttk.Button(btn_frame, text="Пути / Настройки", command=self._open_settings).pack(side="right", padx=4)

        # Основной контейнер с боковой панелью
        main = ttk.Frame(self, style="TFrame")
        main.pack(fill="both", expand=True, padx=0, pady=0)

        # Боковая навигация
        sidebar = ttk.Frame(main, style="Sidebar.TFrame")
        sidebar.pack(side="left", fill="y")
        sidebar.configure(width=240)

        ttk.Label(sidebar, text="НАВИГАЦИЯ", style="Muted.TLabel", font=("Segoe UI", 9, "bold")).pack(
            anchor="w", padx=16, pady=(20, 12))

        self.sidebar_buttons = []
        nav_items = [
            ("🏠 Главная", "home", self._show_home),
            ("📦 Доступные моды", "mods", self._show_mods),
            ("📁 Коллекции", "collections", self._show_collections),
            ("👤 Профили", "profiles", self._show_profiles),
            ("⚙️ Настройки", "settings", self._open_settings),
        ]
        for text, key, cmd in nav_items:
            btn = tk.Button(sidebar, text=text, command=cmd,
                            bg=COLOR_BG_SIDEBAR, fg=COLOR_FG_TEXT, activebackground=COLOR_HOVER,
                            activeforeground="#ffffff", bd=0, padx=16, pady=10,
                            font=("Segoe UI", 10), cursor="hand2", anchor="w", highlightthickness=0)
            btn.pack(fill="x", padx=4, pady=2)
            btn.bind("<Enter>", lambda e, b=btn: b.configure(bg=COLOR_HOVER))
            btn.bind("<Leave>", lambda e, b=btn, k=key: b.configure(bg=COLOR_BG_SIDEBAR if self.active_page != k else COLOR_ACCENT))
            self.sidebar_buttons.append((btn, key))

        # Кнопка снизу в сайдбаре
        ttk.Separator(sidebar, orient="horizontal").pack(fill="x", padx=12, pady=16)
        self.btn_apply = ttk.Button(sidebar, text="Применить профиль к игре", command=self._apply_profile, style="Accent.TButton")
        self.btn_apply.pack(fill="x", padx=12, pady=4)
        self.btn_launch = ttk.Button(sidebar, text="Запуск PZ (Steam)", command=self._launch_steam)
        self.btn_launch.pack(fill="x", padx=12, pady=4)
        self.btn_launch_direct = ttk.Button(sidebar, text="Запуск PZ (exe)", command=self._launch_direct)
        self.btn_launch_direct.pack(fill="x", padx=12, pady=4)

        # Правая часть — контент
        self.content = ttk.Frame(main, style="TFrame")
        self.content.pack(side="right", fill="both", expand=True)

        self._create_home_page()
        self._create_mods_page()
        self._create_collections_page()
        self._create_profiles_page()
        self._create_settings_page()

        self._show_page("home")

    # ---------------------------------------------------------------- страницы
    def _show_page(self, key):
        self.active_page = key
        # Обновить подсветка сайдбара
        for btn, k in self.sidebar_buttons:
            if k == key:
                btn.configure(bg=COLOR_ACCENT, fg="#ffffff")
            else:
                btn.configure(bg=COLOR_BG_SIDEBAR, fg=COLOR_FG_TEXT)
        # Скрыть все страницы
        for widget in self.content.winfo_children():
            widget.pack_forget()
        # Показать нужную
        page = getattr(self, f"_page_{key}")
        page.pack(fill="both", expand=True)

    def _show_home(self):
        self._show_page("home")
    def _show_mods(self):
        self._show_page("mods")
        self._refresh_mods_list()
    def _show_collections(self):
        self._show_page("collections")
        self._refresh_collections_list()
    def _show_profiles(self):
        self._show_page("profiles")
        self._refresh_profiles_list()
        self._update_profile_detail()

    # --- Home
    def _create_home_page(self):
        self._page_home = ttk.Frame(self.content, style="TFrame")
        welcome = ttk.Label(self._page_home, text="Добро пожаловать в PZ Mod Manager",
                            style="PanelTitle.TLabel")
        welcome.pack(anchor="w", padx=24, pady=(24, 8))
        desc = ttk.Label(self._page_home, text="Менеджер модов Project Zomboid с профилями, коллекциями и подгрузкой названий из Steam Workshop",
                         style="Muted.TLabel")
        desc.pack(anchor="w", padx=24, pady=(0, 24))

        # Карточки статистики
        stats_frame = ttk.Frame(self._page_home, style="TFrame")
        stats_frame.pack(fill="x", padx=24, pady=16)

        self.home_card_mods = self._make_stat_card(stats_frame, "Модов", "0")
        self.home_card_profiles = self._make_stat_card(stats_frame, "Профилей", "0")
        self.home_card_collections = self._make_stat_card(stats_frame, "Коллекций", "0")

        ttk.Label(self._page_home, text="Быстрые действия", style="PanelTitle.TLabel").pack(
            anchor="w", padx=24, pady=(24, 8))
        quick = ttk.Frame(self._page_home, style="TFrame")
        quick.pack(fill="x", padx=24, pady=8)
        ttk.Button(quick, text="Сканировать моды", command=self._refresh_mods_list, style="Accent.TButton").pack(side="left", padx=4)
        ttk.Button(quick, text="Создать профиль", command=self._new_profile).pack(side="left", padx=4)
        ttk.Button(quick, text="Импорт коллекции Steam", command=self._import_steam_collection).pack(side="left", padx=4)

    def _make_stat_card(self, parent, label, value):
        card = ttk.Frame(parent, style="Card.TFrame")
        card.pack(side="left", fill="x", expand=True, padx=4)
        card.configure(width=180, height=100)
        ttk.Label(card, text=label, style="Muted.TLabel").pack(anchor="w", padx=16, pady=(16, 4))
        val_lbl = ttk.Label(card, text=value, style="PanelTitle.TLabel")
        val_lbl.pack(anchor="w", padx=16, pady=(0, 16))
        return val_lbl

    # --- Доступные моды
    def _create_mods_page(self):
        self._page_mods = ttk.Frame(self.content, style="TFrame")

        ttk.Label(self._page_mods, text="Доступные моды", style="PanelTitle.TLabel").pack(
            anchor="w", padx=20, pady=(20, 8))

        # Поиск
        search_frame = ttk.Frame(self._page_mods, style="Panel.TFrame")
        search_frame.pack(fill="x", padx=20, pady=(0, 10))
        search_frame.configure(height=40)
        ttk.Label(search_frame, text="Поиск:", style="Muted.TLabel").pack(side="left", padx=10, pady=8)
        self.ent_search = ttk.Entry(search_frame)
        self.ent_search.pack(side="left", fill="x", expand=True, padx=10, pady=8)
        self.ent_search.bind("<KeyRelease>", lambda e: self._refresh_mods_list())

        # Таблица модов
        cols = ("add", "name", "folder", "source", "wid", "desc")
        self.tree_mods = ttk.Treeview(self._page_mods, columns=cols, show="headings",
                                      selectmode="extended", height=14)
        self.tree_mods.heading("add", text="+")
        self.tree_mods.heading("name", text="Название мода")
        self.tree_mods.heading("folder", text="Папка")
        self.tree_mods.heading("source", text="Источник")
        self.tree_mods.heading("wid", text="Workshop ID")
        self.tree_mods.heading("desc", text="Описание")
        self.tree_mods.column("add", width=40, anchor="center")
        self.tree_mods.column("name", width=220)
        self.tree_mods.column("folder", width=140)
        self.tree_mods.column("source", width=80, anchor="center")
        self.tree_mods.column("wid", width=100, anchor="center")
        self.tree_mods.column("desc", width=300)
        self.tree_mods.pack(fill="both", expand=True, padx=20, pady=(0, 10))

        mod_btns = ttk.Frame(self._page_mods, style="Panel.TFrame")
        mod_btns.pack(fill="x", padx=20, pady=8)
        mod_btns.configure(height=36)
        ttk.Button(mod_btns, text="Добавить в профиль", command=self._add_selected_mods, style="Accent.TButton").pack(side="left", padx=4)
        ttk.Button(mod_btns, text="Открыть папку мода", command=self._open_mod_folder).pack(side="left", padx=4)
        ttk.Button(mod_btns, text="Открыть в Steam", command=self._open_mod_steam_page).pack(side="left", padx=4)

        self.lbl_mods_status = ttk.Label(self._page_mods, text="", style="Status.TLabel")
        self.lbl_mods_status.pack(anchor="w", padx=20, pady=(0, 12))

    # --- Коллекции
    def _create_collections_page(self):
        self._page_collections = ttk.Frame(self.content, style="TFrame")
        ttk.Label(self._page_collections, text="Коллекции", style="PanelTitle.TLabel").pack(
            anchor="w", padx=20, pady=(20, 8))

        col_list_frame = ttk.Frame(self._page_collections, style="Panel.TFrame")
        col_list_frame.pack(fill="both", expand=True, padx=20, pady=(0, 10))

        ttk.Label(col_list_frame, text="Сохранённые коллекции:", style="PanelTitle.TLabel").pack(
            anchor="w", padx=12, pady=(10, 4))
        self.lb_collections = tk.Listbox(col_list_frame, height=6, bg=COLOR_BG_INPUT, fg=COLOR_FG_TEXT,
                                         selectbackground=COLOR_ACCENT, selectforeground="#ffffff",
                                         borderwidth=0, highlightthickness=0, font=("Segoe UI", 10),
                                         exportselection=False)
        self.lb_collections.pack(fill="both", expand=True, padx=12, pady=(0, 8))
        self.lb_collections.bind("<<ListboxSelect>>", lambda e: self._on_collection_select())

        coll_btns = ttk.Frame(col_list_frame, style="Panel.TFrame")
        coll_btns.pack(fill="x", padx=12, pady=(0, 10))
        ttk.Button(coll_btns, text="Импорт из Steam", command=self._import_steam_collection, style="Accent.TButton").pack(side="left", padx=2)
        ttk.Button(coll_btns, text="Новая пустая", command=self._new_collection).pack(side="left", padx=2)
        ttk.Button(coll_btns, text="Удалить", command=self._delete_collection).pack(side="left", padx=2)

        ttk.Label(col_list_frame, text="Моды внутри коллекции:", style="PanelTitle.TLabel").pack(
            anchor="w", padx=12, pady=(10, 4))
        self.lb_coll_mods = tk.Listbox(col_list_frame, height=6, bg=COLOR_BG_INPUT, fg=COLOR_FG_TEXT,
                                       selectbackground=COLOR_ACCENT, selectforeground="#ffffff",
                                       borderwidth=0, highlightthickness=0, font=("Segoe UI", 10))
        self.lb_coll_mods.pack(fill="both", expand=True, padx=12, pady=(0, 10))

        coll_btns2 = ttk.Frame(col_list_frame, style="Panel.TFrame")
        coll_btns2.pack(fill="x", padx=12, pady=(0, 10))
        ttk.Button(coll_btns2, text="Добавить все в профиль", command=self._apply_collection_to_profile).pack(side="left", padx=2)
        ttk.Button(coll_btns2, text="Удалить мод из коллекции", command=self._remove_coll_mod).pack(side="left", padx=2)

    # --- Профили
    def _create_profiles_page(self):
        self._page_profiles = ttk.Frame(self.content, style="TFrame")
        ttk.Label(self._page_profiles, text="Профили (сборки модов)", style="PanelTitle.TLabel").pack(
            anchor="w", padx=20, pady=(20, 8))

        prof_split = ttk.Frame(self._page_profiles, style="TFrame")
        prof_split.pack(fill="both", expand=True, padx=20, pady=8)

        # Список профилей
        prof_left = ttk.Frame(prof_split, style="Panel.TFrame")
        prof_left.pack(side="left", fill="y", padx=(0, 8))
        prof_left.configure(width=260)

        ttk.Label(prof_left, text="Профили:", style="PanelTitle.TLabel").pack(anchor="w", padx=12, pady=(10, 4))
        self.lb_profiles = tk.Listbox(prof_left, height=10, bg=COLOR_BG_INPUT, fg=COLOR_FG_TEXT,
                                      selectbackground=COLOR_ACCENT, selectforeground="#ffffff",
                                      borderwidth=0, highlightthickness=0, font=("Segoe UI", 10),
                                      exportselection=False)
        self.lb_profiles.pack(fill="both", expand=True, padx=12, pady=(0, 8))
        self.lb_profiles.bind("<<ListboxSelect>>", lambda e: self._on_profile_select())

        prof_btns = ttk.Frame(prof_left, style="Panel.TFrame")
        prof_btns.pack(fill="x", padx=12, pady=(0, 10))
        ttk.Button(prof_btns, text="Новый", width=8, command=self._new_profile).pack(side="left", padx=2)
        ttk.Button(prof_btns, text="Удалить", width=8, command=self._delete_profile).pack(side="left", padx=2)
        ttk.Button(prof_btns, text="Активный", width=10, command=self._set_active_profile).pack(side="left", padx=2)

        # Моды профиля
        prof_right = ttk.Frame(prof_split, style="Panel.TFrame")
        prof_right.pack(side="left", fill="both", expand=True)
        ttk.Label(prof_right, text="Моды профиля (порядок загрузки):", style="PanelTitle.TLabel").pack(
            anchor="w", padx=12, pady=(10, 4))
        self.lb_profile_mods = tk.Listbox(prof_right, height=10, bg=COLOR_BG_INPUT, fg=COLOR_FG_TEXT,
                                          selectbackground=COLOR_ACCENT, selectforeground="#ffffff",
                                          borderwidth=0, highlightthickness=0, font=("Segoe UI", 10),
                                          exportselection=False)
        self.lb_profile_mods.pack(fill="both", expand=True, padx=12, pady=(0, 8))

        pbtns = ttk.Frame(prof_right, style="Panel.TFrame")
        pbtns.pack(fill="x", padx=12, pady=(0, 10))
        ttk.Button(pbtns, text="Вверх", width=7, command=lambda: self._move_profile_mod(-1)).pack(side="left", padx=2)
        ttk.Button(pbtns, text="Вниз", width=7, command=lambda: self._move_profile_mod(1)).pack(side="left", padx=2)
        ttk.Button(pbtns, text="Удалить из профиля", command=self._remove_profile_mod).pack(side="left", padx=2)

        self.lbl_profiles_status = ttk.Label(self._page_profiles, text="", style="Status.TLabel")
        self.lbl_profiles_status.pack(anchor="w", padx=20, pady=(0, 12))

    # --- Настройки
    def _create_settings_page(self):
        self._page_settings = ttk.Frame(self.content, style="TFrame")
        ttk.Label(self._page_settings, text="Пути и настройки", style="PanelTitle.TLabel").pack(
            anchor="w", padx=20, pady=(20, 8))

        card = ttk.Frame(self._page_settings, style="Card.TFrame")
        card.pack(fill="x", padx=20, pady=16)

        rows = [
            ("Steam:", "steam_path", self.paths.steam_path or ""),
            ("Project Zomboid (установка):", "pz_path", self.paths.pz_install or ""),
            ("Пользовательская папка Zomboid:", "user_zomboid", self.paths.user_zomboid or ""),
        ]
        self.settings_entries = {}
        for label_text, key, default in rows:
            row = ttk.Frame(card, style="Card.TFrame")
            row.pack(fill="x", padx=16, pady=8)
            ttk.Label(row, text=label_text, width=32, anchor="w").pack(side="left")
            ent = ttk.Entry(row)
            ent.insert(0, default)
            ent.pack(side="left", fill="x", expand=True, padx=(8, 4))
            self.settings_entries[key] = ent
            ttk.Button(row, text="Обзор", width=10,
                       command=lambda e=ent: self._pick_folder(e)).pack(side="left")

        btns = ttk.Frame(self._page_settings, style="TFrame")
        btns.pack(fill="x", padx=20, pady=16)
        ttk.Button(btns, text="Сохранить", command=self._save_settings_from_ui, style="Accent.TButton").pack(side="left", padx=4)
        ttk.Button(btns, text="Закрыть", command=lambda: self._show_page("home")).pack(side="left", padx=4)

    # ---------------------------------------------------------------- обновление списков
    def _refresh_paths_label(self):
        pz = self.paths.pz_install or "(не найден)"
        wz = self.paths.user_zomboid or "(не найдена)"
        active = ""
        if self.active_profile_id:
            pr = next((p for p in self.profiles if p["id"] == self.active_profile_id), None)
            if pr:
                active = f"  |  Активный профиль: {pr['name']}"
        self.lbl_paths.config(text=f"PZ: {pz}{active}")
        state = "normal" if (self.paths.pz_install and self.paths.mods_dir) else "disabled"
        self.btn_apply.config(state=state)
        self.btn_launch.config(state=state)
        self.btn_launch_direct.config(state=state)
        self.home_card_mods.config(text=str(len(self.all_mods)))
        self.home_card_profiles.config(text=str(len(self.profiles)))
        self.home_card_collections.config(text=str(len(self.collections)))

    def _refresh_mods_list(self):
        self.all_mods = self.scanner.scan()
        # Сразу подставляем названия из кэша для workshop-модов (без интернета)
        cache_hits = 0
        for mod in self.all_mods.values():
            if mod.get("source") == "workshop":
                wid = mod.get("workshop_id", "")
                if wid and wid in self.workshop_names_cache:
                    cached_name = self.workshop_names_cache[wid]
                    if cached_name and cached_name != mod["name"]:
                        mod["name"] = cached_name
                        mod["need_steam_name"] = False
                        cache_hits += 1

        query = self.ent_search.get().strip().lower()
        for iid in self.tree_mods.get_children():
            self.tree_mods.delete(iid)

        current_mods = set()
        pr = self._get_current_profile()
        if pr:
            current_mods = set(pr.get("mods", []))

        debug_lines = []
        for mod in self.all_mods.values():
            name = mod["name"]
            folder_name = Path(mod["path"]).name
            if query and query not in name.lower() and query not in mod["id"].lower() and query not in folder_name.lower():
                continue
            source = "Workshop" if mod["source"] == "workshop" else "Локальный"
            wid = mod.get("workshop_id", "")
            tag = "inprofile" if mod["id"] in current_mods else ""
            desc = mod.get("desc", "")
            if len(desc) > 100:
                desc = desc[:100] + "..."
            self.tree_mods.insert("", "end", iid=mod["id"],
                                  values=("+", name, folder_name, source, wid, desc), tags=(tag,))
            if len(debug_lines) < 8:
                debug_lines.append(f"  {mod['id']}: name='{name}' folder='{folder_name}' source='{mod['source']}'")

        self.tree_mods.tag_configure("inprofile", background="#3a3a46")
        stats = getattr(self.scanner, "_last_scan_stats", (0, 0, 0))
        total, named, fallback = stats
        self.lbl_mods_status.config(
            text=f"Модов найдено: {total}  |  с именами: {named}  |  без имени: {fallback}  |  из кэша: {cache_hits}"
        )
        if debug_lines:
            print("\n=== PZ Mod Manager: первые моды ===")
            for d in debug_lines:
                print(d)
            print("================================\n")

        self._start_steam_name_fetch()
        self._refresh_paths_label()

    def _start_steam_name_fetch(self, force: bool = False):
        if self.steam_fetch_thread and self.steam_fetch_thread.is_alive():
            return
        self.stop_fetch = False
        ids_to_fetch = self.scanner.get_workshop_ids_needing_names(self.all_mods)
        if not force:
            ids_to_fetch = [wid for wid in ids_to_fetch if wid not in self.workshop_names_cache]
        if not ids_to_fetch:
            if force:
                messagebox.showinfo("Названия из Steam", "Все моды уже имеют названия.")
            return
        self.lbl_mods_status.config(text=f"Загрузка названий из Steam: 0/{len(ids_to_fetch)}...")
        self.steam_fetch_thread = threading.Thread(
            target=self._fetch_steam_names_worker, args=(ids_to_fetch, force), daemon=True
        )
        self.steam_fetch_thread.start()

    def _fetch_steam_names_worker(self, workshop_ids: list, force: bool = False):
        total = len(workshop_ids)
        found_count = 0
        for i, wid in enumerate(workshop_ids):
            if self.stop_fetch:
                break
            name = fetch_workshop_mod_name(wid, self.workshop_names_cache, save_immediately=False, use_cache=not force)
            if name:
                found_count += 1
                mod_id = f"workshop_{wid}"
                if mod_id in self.all_mods:
                    old_name = self.all_mods[mod_id]["name"]
                    self.all_mods[mod_id]["name"] = name
                    self.all_mods[mod_id]["need_steam_name"] = False
                    self.after(0, self._update_mod_name_in_tree, mod_id, name, old_name)
            self.after(0, lambda i=i, total=total: self.lbl_mods_status.config(
                text=f"Загрузка названий из Steam: {i+1}/{total} (найдено: {found_count})..."
            ))
            time.sleep(0.4)
        save_workshop_names_cache(self.workshop_names_cache)
        self.after(0, self._steam_names_fetch_done, total, found_count)

    def _stop_fetch_names(self):
        self.stop_fetch = True

    def _update_mod_name_in_tree(self, mod_id: str, new_name: str, old_name: str):
        if not self.tree_mods.exists(mod_id):
            return
        item = self.tree_mods.item(mod_id)
        values = list(item["values"])
        values[1] = new_name
        self.tree_mods.item(mod_id, values=values)

    def _steam_names_fetch_done(self, total: int, found_count: int):
        self.lbl_mods_status.config(
            text=f"Готово: найдено {found_count} из {total} названий через Steam"
        )
        self.steam_fetch_thread = None

    def _fetch_steam_names_async(self):
        self._start_steam_name_fetch(force=False)

    def _fetch_steam_names_force(self):
        ids_to_fetch = self.scanner.get_workshop_ids_needing_names(self.all_mods)
        if not ids_to_fetch:
            messagebox.showinfo("Названия из Steam", "Все моды уже имеют названия.")
            return
        self._start_steam_name_fetch(force=True)

    def _refresh_profiles_list(self):
        self.lb_profiles.delete(0, tk.END)
        for pr in self.profiles:
            mark = "● " if pr["id"] == self.active_profile_id else ""
            self.lb_profiles.insert(tk.END, mark + pr["name"])
        if self.profiles:
            for idx, pr in enumerate(self.profiles):
                if pr["id"] == self.active_profile_id:
                    self.lb_profiles.selection_set(idx)
                    self.lb_profiles.see(idx)
                    break

    def _refresh_collections_list(self):
        self.lb_collections.delete(0, tk.END)
        for c in self.collections:
            self.lb_collections.insert(tk.END, c["name"])

    # ---------------------------------------------------------------- профили
    def _get_current_profile(self):
        sel = self.lb_profiles.curselection()
        if not sel:
            return None
        idx = sel[0]
        return self.profiles[idx] if 0 <= idx < len(self.profiles) else None

    def _on_profile_select(self):
        self._update_profile_detail()

    def _update_profile_detail(self):
        self.lb_profile_mods.delete(0, tk.END)
        pr = self._get_current_profile()
        if not pr:
            return
        for mid in pr.get("mods", []):
            mod = self.all_mods.get(mid)
            if mod:
                name = mod["name"]
                src = mod["source"]
                wid = mod.get("workshop_id", "")
                label = f"[{src}] {name}"
                if wid:
                    label += f"  (Workshop: {wid})"
            else:
                label = f"[?] {mid}"
            self.lb_profile_mods.insert(tk.END, label)

    def _new_profile(self):
        name = tk.simpledialog.askstring("Новый профиль", "Введите имя профиля:", parent=self)
        if not name:
            return
        name = name.strip()
        if not name:
            return
        if any(p["name"].lower() == name.lower() for p in self.profiles):
            messagebox.showwarning("Уже есть", "Профиль с таким именем уже существует.")
            return
        profile = {
            "id": self._new_uid(),
            "name": name,
            "mods": [],
            "created": now_iso(),
            "modified": now_iso(),
        }
        self.profiles.append(profile)
        self._save_profiles()
        self._refresh_profiles_list()
        for idx, pr in enumerate(self.profiles):
            if pr["id"] == profile["id"]:
                self.lb_profiles.selection_set(idx)
                self.lb_profiles.see(idx)
                break
        self._update_profile_detail()

    def _delete_profile(self):
        pr = self._get_current_profile()
        if not pr:
            messagebox.showwarning("Выберите профиль", "Выберите профиль в списке.")
            return
        if messagebox.askyesno("Удаление", f"Удалить профиль '{pr['name']}'?"):
            self.profiles = [p for p in self.profiles if p["id"] != pr["id"]]
            if self.active_profile_id == pr["id"]:
                self.active_profile_id = None
                self.settings["active_profile_id"] = None
                safe_json_save(SETTINGS_FILE, self.settings)
            self._save_profiles()
            self._refresh_profiles_list()
            self._update_profile_detail()
            self._refresh_paths_label()

    def _set_active_profile(self):
        pr = self._get_current_profile()
        if not pr:
            messagebox.showwarning("Выберите профиль", "Выберите профиль в списке.")
            return
        self.active_profile_id = pr["id"]
        self.settings["active_profile_id"] = self.active_profile_id
        safe_json_save(SETTINGS_FILE, self.settings)
        self._refresh_profiles_list()
        self._update_profile_detail()
        self._refresh_paths_label()
        messagebox.showinfo("Активный профиль", f"Активный профиль: {pr['name']}")

    def _add_selected_mods(self):
        pr = self._get_current_profile()
        if not pr:
            messagebox.showwarning("Выберите профиль", "Сначала выберите/создайте профиль.")
            return
        selected = self.tree_mods.selection()
        if not selected:
            return
        existing = set(pr.get("mods", []))
        added = 0
        for mid in selected:
            if mid not in existing:
                pr.setdefault("mods", []).append(mid)
                existing.add(mid)
                added += 1
        if added:
            pr["modified"] = now_iso()
            self._save_profiles()
            self._update_profile_detail()
            self._refresh_mods_list()
            messagebox.showinfo("Готово", f"Добавлено модов: {added}")

    def _remove_profile_mod(self):
        pr = self._get_current_profile()
        if not pr:
            return
        sel = self.lb_profile_mods.curselection()
        if not sel:
            return
        idx = sel[0]
        mods = pr.get("mods", [])
        if 0 <= idx < len(mods):
            mods.pop(idx)
            pr["modified"] = now_iso()
            self._save_profiles()
            self._update_profile_detail()
            self._refresh_mods_list()

    def _move_profile_mod(self, direction):
        pr = self._get_current_profile()
        if not pr:
            return
        sel = self.lb_profile_mods.curselection()
        if not sel:
            return
        idx = sel[0]
        mods = pr.get("mods", [])
        new_idx = idx + direction
        if 0 <= new_idx < len(mods):
            mods[idx], mods[new_idx] = mods[new_idx], mods[idx]
            pr["modified"] = now_iso()
            self._save_profiles()
            self._update_profile_detail()
            self.lb_profile_mods.selection_set(new_idx)

    # ---------------------------------------------------------------- коллекции
    def _on_collection_select(self):
        sel = self.lb_collections.curselection()
        if not sel:
            self.lb_coll_mods.delete(0, tk.END)
            return
        idx = sel[0]
        c = self.collections[idx]
        self.lb_coll_mods.delete(0, tk.END)
        for mid in c.get("mods", []):
            mod = self.all_mods.get(mid)
            if mod:
                name = mod["name"]
                src = mod["source"]
                wid = mod.get("workshop_id", "")
                label = f"[{src}] {name}"
                if wid:
                    label += f"  (Workshop: {wid})"
            else:
                label = f"[?] {mid}"
            self.lb_coll_mods.insert(tk.END, label)

    def _new_collection(self):
        name = tk.simpledialog.askstring("Новая коллекция", "Название коллекции:", parent=self)
        if not name:
            return
        name = name.strip()
        if any(c["name"].lower() == name.lower() for c in self.collections):
            messagebox.showwarning("Есть уже", "Коллекция с таким именем уже существует.")
            return
        col = {"id": self._new_uid(), "name": name, "mods": [], "source": "manual", "created": now_iso()}
        self.collections.append(col)
        self._save_collections()
        self._refresh_collections_list()
        for i, c in enumerate(self.collections):
            if c["id"] == col["id"]:
                self.lb_collections.selection_set(i)
                self.lb_collections.see(i)
                break
        self._on_collection_select()

    def _delete_collection(self):
        sel = self.lb_collections.curselection()
        if not sel:
            messagebox.showwarning("Выберите коллекцию", "Выберите коллекцию.")
            return
        idx = sel[0]
        c = self.collections[idx]
        if messagebox.askyesno("Удаление", f"Удалить коллекцию '{c['name']}'?"):
            self.collections.pop(idx)
            self._save_collections()
            self._refresh_collections_list()
            self.lb_coll_mods.delete(0, tk.END)

    def _import_steam_collection(self):
        raw = tk.simpledialog.askstring(
            "Импорт коллекции Steam",
            "Вставьте ссылку на коллекцию Steam Workshop или её ID (цифры в конце ссылки):",
            parent=self,
        )
        if not raw:
            return
        raw = raw.strip()
        cid = re.search(r"(\d{6,})", raw)
        if not cid:
            messagebox.showerror("Ошибка", "Не удалось найти ID коллекции в ссылке.")
            return
        cid = cid.group(1)
        self.lbl_mods_status.config(text="Загрузка коллекции из Steam...")
        self.update_idletasks()
        member_ids = fetch_steam_collection_members(cid)
        if not member_ids:
            messagebox.showwarning(
                "Не найдено",
                "Не удалось получитьメンバー коллекции. Проверьте подключение к интернету и правильность ID."
            )
            self.lbl_mods_status.config(text="")
            return
        name = tk.simpledialog.askstring("Название", "Название коллекции в менеджере:", initialvalue=f"Steam {cid}", parent=self)
        if not name:
            self.lbl_mods_status.config(text="")
            return
        name = name.strip()
        col = {"id": self._new_uid(), "name": name, "mods": [], "source": "steam",
               "steam_collection_id": cid, "created": now_iso()}
        added = 0
        for wid in member_ids:
            mod_id = f"workshop_{wid}"
            col["mods"].append(mod_id)
            added += 1
        self.collections.append(col)
        self._save_collections()
        self._refresh_mods_list()
        self._refresh_collections_list()
        self.lbl_mods_status.config(text=f"Импортировано модов: {added}")
        messagebox.showinfo("Готово", f"Коллекция '{name}' импортирована. Моды: {added}.\n"
                                      "Моды, ещё не скачанные через Steam, будут добавлены после загрузки.")

    def _apply_collection_to_profile(self):
        pr = self._get_current_profile()
        if not pr:
            messagebox.showwarning("Выберите профиль", "Выберите профиль.")
            return
        sel = self.lb_collections.curselection()
        if not sel:
            messagebox.showwarning("Выберите коллекцию", "Выберите коллекцию.")
            return
        idx = sel[0]
        c = self.collections[idx]
        existing = set(pr.get("mods", []))
        added = 0
        for mid in c.get("mods", []):
            if mid not in existing:
                pr.setdefault("mods", []).append(mid)
                existing.add(mid)
                added += 1
        if added:
            pr["modified"] = now_iso()
            self._save_profiles()
            self._update_profile_detail()
            self._refresh_mods_list()
            messagebox.showinfo("Готово", f"Из коллекции '{c['name']}' добавлено модов: {added}")
        else:
            messagebox.showinfo("Нет нового", "Все моды коллекции уже есть в профиле.")

    def _remove_coll_mod(self):
        sel_c = self.lb_collections.curselection()
        sel_m = self.lb_coll_mods.curselection()
        if not sel_c or not sel_m:
            return
        c = self.collections[sel_c[0]]
        idx = sel_m[0]
        mods = c.get("mods", [])
        if 0 <= idx < len(mods):
            mods.pop(idx)
            self._save_collections()
            self._on_collection_select()

    # ---------------------------------------------------------------- применение профиля
    def _apply_profile(self):
        pr = self._get_current_profile()
        if not pr:
            if self.active_profile_id:
                pr = next((p for p in self.profiles if p["id"] == self.active_profile_id), None)
            else:
                messagebox.showwarning("Нет профиля", "Выберите профиль для применения.")
                return
        mods_dir = Path(self.paths.mods_dir)
        if not mods_dir.exists():
            try:
                mods_dir.mkdir(parents=True, exist_ok=True)
            except Exception as e:
                messagebox.showerror("Ошибка", f"Не удалось создать папку модов:\n{e}")
                return

        removed = self._cleanup_previous_links(mods_dir)
        created = []
        skipped = []
        order = pr.get("mods", [])
        for idx, mid in enumerate(order):
            mod = self.all_mods.get(mid)
            if not mod:
                skipped.append(mid)
                continue
            src = Path(mod["path"])
            if not src.exists():
                skipped.append(f"{mid} (папка не найдена)")
                continue
            safe = re.sub(r'[^\w.\- ]', '_', mod["name"]) or mod["id"]
            dst_name = f"{idx+1:03d}_{safe}"
            dst = mods_dir / dst_name
            try:
                if dst.exists() or dst.is_symlink():
                    if dst.is_symlink() or dst.is_file():
                        dst.unlink()
                    else:
                        shutil.rmtree(dst)
                try:
                    os.symlink(src, dst, target_is_directory=True)
                except (OSError, NotImplementedError):
                    shutil.copytree(src, dst)
                created.append(dst_name)
            except Exception as e:
                skipped.append(f"{mid}: {e}")
        self.last_applied_links = [str(mods_dir / n) for n in created]
        self.settings["last_applied_links"] = self.last_applied_links
        safe_json_save(SETTINGS_FILE, self.settings)
        pr["modified"] = now_iso()
        self._save_profiles()

        msg = f"Профиль '{pr['name']}' применён.\nСоздано ссылок: {len(created)}"
        if skipped:
            msg += f"\nПропущено: {len(skipped)}\n" + "\n".join(skipped[:10])
        messagebox.showinfo("Применено", msg)
        self.lbl_mods_status.config(text=f"Профиль '{pr['name']}' применён к {mods_dir}")
        self._refresh_paths_label()

    def _cleanup_previous_links(self, mods_dir: Path):
        removed = 0
        for link_path in self.last_applied_links:
            p = Path(link_path)
            try:
                if p.exists() or p.is_symlink():
                    if p.is_symlink() or p.is_file():
                        p.unlink()
                    else:
                        shutil.rmtree(p)
                    removed += 1
            except Exception:
                pass
        return removed

    # ---------------------------------------------------------------- запуск игры
    def _launch_steam(self):
        if not self.paths.pz_install:
            messagebox.showerror("PZ не найден", "Project Zomboid не найден. Настройте пути.")
            return
        try:
            subprocess.Popen(["steam://run/" + PZ_APPID], shell=True)
        except Exception as e:
            messagebox.showerror("Ошибка запуска", f"Не удалось запустить через Steam:\n{e}")

    def _launch_direct(self):
        if not self.paths.pz_install:
            messagebox.showerror("PZ не найден", "Project Zomboid не найден. Настройте пути.")
            return
        exe64 = Path(self.paths.pz_install) / "ProjectZomboid64.exe"
        exe32 = Path(self.paths.pz_install) / "ProjectZomboid.exe"
        exe = exe64 if exe64.exists() else (exe32 if exe32.exists() else None)
        if not exe:
            messagebox.showerror("Не найден exe", "Не найден ProjectZomboid.exe в папке игры.")
            return
        try:
            subprocess.Popen([str(exe)], cwd=str(exe.parent))
        except Exception as e:
            messagebox.showerror("Ошибка запуска", f"Не удалось запустить:\n{e}")

    # ---------------------------------------------------------------- папки / настройки
    def _open_mods_dir(self):
        d = self.paths.mods_dir
        if not d or not os.path.exists(d):
            messagebox.showwarning("Папка не найдена", f"Папка модов не найдена:\n{d}")
            return
        os.startfile(d)

    def _open_app_dir(self):
        os.startfile(str(BASE_DIR))

    def _open_mod_folder(self):
        sel = self.tree_mods.selection()
        if not sel:
            return
        mod = self.all_mods.get(sel[0])
        if not mod:
            return
        p = mod["path"]
        if os.path.exists(p):
            os.startfile(p)

    def _open_mod_steam_page(self):
        sel = self.tree_mods.selection()
        if not sel:
            return
        mod = self.all_mods.get(sel[0])
        if not mod or mod.get("source") != "workshop":
            messagebox.showwarning("Не workshop-мод", "Эту функцию можно использовать только для модов из Steam Workshop.")
            return
        wid = mod.get("workshop_id", "")
        if not wid:
            return
        url = f"https://steamcommunity.com/sharedfiles/filedetails/?id={wid}"
        try:
            webbrowser.open(url)
        except Exception as e:
            messagebox.showerror("Ошибка", f"Не удалось открыть страницу в браузере:\n{e}")

    def _open_settings(self):
        self._show_page("settings")
        for key, ent in self.settings_entries.items():
            val = ""
            if key == "steam_path":
                val = self.paths.steam_path or ""
            elif key == "pz_path":
                val = self.paths.pz_install or ""
            elif key == "user_zomboid":
                val = self.paths.user_zomboid or ""
            ent.delete(0, tk.END)
            ent.insert(0, val)

    def _save_settings_from_ui(self):
        self.settings["steam_path"] = self.settings_entries["steam_path"].get().strip()
        self.settings["pz_path"] = self.settings_entries["pz_path"].get().strip()
        self.settings["user_zomboid"] = self.settings_entries["user_zomboid"].get().strip()
        safe_json_save(SETTINGS_FILE, self.settings)
        self.paths = SteamPaths()
        self.paths.steam_path = self.settings.get("steam_path") or self.paths.steam_path
        if self.settings.get("pz_path"):
            self.paths.pz_install = self.settings["pz_path"]
        if self.settings.get("user_zomboid"):
            self.paths.user_zomboid = self.settings["user_zomboid"]
            self.paths.mods_dir = str(Path(self.settings["user_zomboid"]) / "mods")
        self.scanner = ModScanner(self.paths)
        self._refresh_paths_label()
        self._refresh_mods_list()
        messagebox.showinfo("Сохранено", "Настройки сохранены.")
        self._show_page("home")

    def _pick_folder(self, entry):
        d = filedialog.askdirectory(parent=self, title="Выберите папку")
        if d:
            entry.delete(0, tk.END)
            entry.insert(0, d)

    # ---------------------------------------------------------------- сохранение данных
    def _save_profiles(self):
        safe_json_save(PROFILES_FILE, self.profiles)

    def _save_collections(self):
        safe_json_save(COLLECTIONS_FILE, self.collections)

    @staticmethod
    def _new_uid() -> str:
        import uuid
        return str(uuid.uuid4())[:8]


# ---------------------------------------------------------------- точка входа
def main():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    app = PZModManager()
    app.mainloop()


if __name__ == "__main__":
    main()
