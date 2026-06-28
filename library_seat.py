#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
学习通 - 图书馆自动抢座脚本（通用版，支持任意高校）
版本：v2.0（交互登录 + 自动检测学校 + 预约规则校验）

【v2.0 新功能】
- 启动时直接输入手机号+密码，无需手动编辑代码
- 登录后自动识别所属学校和图书馆预约系统
- 自动拉取图书馆预约规则（开放时间/预约窗口），非预约时段拒绝操作
- 去除学校硬编码，适配所有使用超星学习通的高校

【风控说明】
- 全程模拟安卓手机APP真人操作
- 预热Cookie：首页 → 个人中心 → 图书馆页
- 遇到403/验证码自动退避指数延迟
- Cookie持久化

【运行方式】
    python library_seat.py
    # 或双击EXE
"""

# ─────────────────────────────────────────────
#  ██  启动前：自动检测并安装缺失依赖
# ─────────────────────────────────────────────

import sys
import subprocess
import importlib.util

_REQUIRED_PACKAGES = {
    "requests": "requests>=2.31.0",
    "PIL":      "Pillow>=9.0.0",
    "ddddocr":  "ddddocr>=1.4.11",
    "schedule": "schedule>=1.2.0",
    "wxpusher": "wxpusher>=2.0.0",
}

def _ensure_dependencies():
    if getattr(sys, "frozen", False):
        return
    missing = []
    for import_name, pip_name in _REQUIRED_PACKAGES.items():
        if importlib.util.find_spec(import_name) is None:
            missing.append(pip_name)
    if not missing:
        print("[依赖检测] ✅ 所有依赖已就绪")
        return
    print(f"[依赖检测] ⚠️  检测到 {len(missing)} 个缺失依赖: {', '.join(missing)}")
    print("[依赖检测] 正在自动安装（可能需要1-3分钟）...")
    python_exe = sys.executable
    for pkg in missing:
        print(f"  → 安装 {pkg} ...")
        try:
            subprocess.check_call(
                [python_exe, "-m", "pip", "install", pkg, "-q"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=300
            )
            print(f"  ✓ {pkg} 安装完成")
        except subprocess.CalledProcessError:
            print(f"  ✗ {pkg} 安装失败，请手动: pip install {pkg}")
        except subprocess.TimeoutExpired:
            print(f"  ✗ {pkg} 安装超时，请手动: pip install {pkg}")
    print("[依赖检测] 安装流程结束")

_ensure_dependencies()

# ─────────────────────────────────────────────
# 标准库
# ─────────────────────────────────────────────

import os
import json
import time
import random
import logging
import datetime
import threading
import traceback
from io import BytesIO
from pathlib import Path

import requests
from PIL import Image
import ddddocr
import schedule

# ─────────────────────────────────────────────
#  ██  配置文件（config.json）
# ─────────────────────────────────────────────

_DEFAULT_CONFIG = {
    # 账号 — 启动时交互输入，不硬编码
    "phone":    "",
    "password": "",

    # 自动检测的学校信息（登录后填充）
    "school": {
        "name":      "",   # 学校名称（自动识别）
        "org_id":    "",   # 机构ID（自动识别）
        "lib_id":    "",   # 图书馆系统ID（自动识别）
    },

    # 图书馆预约规则（自动拉取）
    "library_rules": {
        "open_time":      "",   # 开放时间，如 "08:00-22:30"
        "booking_window": "",   # 预约窗口，如 "每天 07:00-21:00"
        "max_advance":    1,    # 最多提前几天预约
        "daily_limit":    1,    # 每天最多预约次数
        "rules_text":     "",   # 规则原文
    },

    # 抢座时间（24小时制，例如 "08:00:00"）
    "grab_time": "08:00:00",

    # 目标座位配置
    "target": {
        "segment_id": "",        # 空 = 自动匹配上次或遍历
        "date_offset": 1,        # 0=今天, 1=明天
        "seat_ids": [],          # 优先座位；空=遍历全部可用
    },

    # 微信推送（WxPusher）
    "wxpusher": {
        "enabled": False,
        "app_token": "",
        "uid":       "",
    },

    # 风控参数
    "risk_control": {
        "min_delay":        1.5,
        "max_delay":        4.0,
        "poll_interval":    2.5,
        "max_retry":        5,
        "ban_backoff_base": 10,
    },

    # 持久化路径
    "cookie_file":    "cookies.json",
    "last_seat_file": "last_seat.json",
}

# 全局配置（运行中可变）
CONFIG = None


def load_config() -> dict:
    """加载 config.json，不存在则用默认值"""
    path = "config.json"
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                cfg = json.load(f)
            # 合并缺失字段
            for key, val in _DEFAULT_CONFIG.items():
                if key not in cfg:
                    cfg[key] = val
            return cfg
        except Exception:
            pass
    return dict(_DEFAULT_CONFIG)


def save_config(cfg: dict) -> None:
    """保存配置到 config.json（不覆盖已有字段）"""
    path = "config.json"
    with open(path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)


# ─────────────────────────────────────────────
#  ██  交互式账号输入
# ─────────────────────────────────────────────

def interactive_setup(cfg: dict) -> dict:
    """
    首次运行 / 账号为空时，交互输入手机号和密码
    保存到 config.json，下次启动自动读取
    """
    changed = False

    if not cfg.get("phone"):
        print()
        print("=" * 50)
        print("  首次使用，请输入学习通账号")
        print("=" * 50)
        phone = input("  手机号: ").strip()
        if phone:
            cfg["phone"] = phone
            changed = True
        else:
            print("  ❌ 手机号不能为空")
            sys.exit(1)

    if not cfg.get("password"):
        import getpass
        password = getpass.getpass("  密码（输入时不显示）: ").strip()
        if password:
            cfg["password"] = password
            changed = True
        else:
            print("  ❌ 密码不能为空")
            sys.exit(1)

    # WxPusher 可选配置
    wx = cfg.get("wxpusher", {})
    if not wx.get("app_token") and not wx.get("uid"):
        print()
        print("  微信推送（可选，跳过不影响使用）")
        print("  获取Token: https://wxpusher.zjiecode.com/")
        token = input("  AppToken（回车跳过）: ").strip()
        uid   = input("  UID（回车跳过）: ").strip()
        if token and uid:
            cfg["wxpusher"]["enabled"] = True
            cfg["wxpusher"]["app_token"] = token
            cfg["wxpusher"]["uid"] = uid
            changed = True
        else:
            cfg["wxpusher"]["enabled"] = False

    if changed:
        save_config(cfg)
        print("  ✅ 配置已保存到 config.json")

    return cfg


# ─────────────────────────────────────────────
#  ██  API端点
# ─────────────────────────────────────────────

API = {
    # 登录
    "captcha":      "https://passport2.chaoxing.com/num/code",
    "login":        "https://passport2.chaoxing.com/login",

    # 用户信息（用于自动识别学校）
    "user_info":    "https://i.chaoxing.com/base",
    "school_list":  "https://i.chaoxing.com/v2/user/schoolList",

    # 主站预热
    "home":         "https://i.chaoxing.com/base",
    "profile":      "https://i.chaoxing.com/base?t=3",

    # 图书馆（通用超星办公系统）
    "lib_home":     "https://office.chaoxing.com/front/apps/seat/index",
    "lib_index":    "https://office.chaoxing.com/data/apps/seat/index",
    "lib_apps":     "https://office.chaoxing.com/data/apps/list",
    "lib_rules":    "https://office.chaoxing.com/data/apps/seat/getlibraryinfo",
    "seat_list":    "https://office.chaoxing.com/data/apps/seat/getseatlistinfo",
    "seat_lock":    "https://office.chaoxing.com/data/apps/seat/submit",
}

# ─────────────────────────────────────────────
#  ██  日志
# ─────────────────────────────────────────────

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler("library_seat.log", encoding="utf-8"),
    ]
)
log = logging.getLogger("LibSeat")


# ─────────────────────────────────────────────
#  ██  工具函数（风控相关）
# ─────────────────────────────────────────────

def human_sleep(min_s: float = None, max_s: float = None) -> None:
    """【风控点1】模拟真人随机等待"""
    rc = CONFIG["risk_control"]
    lo = min_s if min_s is not None else rc["min_delay"]
    hi = max_s if max_s is not None else rc["max_delay"]
    delay = random.uniform(lo, hi) + random.gauss(0, 0.15)
    delay = max(0.5, delay)
    log.debug(f"等待 {delay:.2f}s ...")
    time.sleep(delay)


def rand_ua() -> str:
    """【风控点2】随机安卓手机UA"""
    return random.choice([
        "Mozilla/5.0 (Linux; Android 13; SM-S9080) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/114.0.5735.110 Mobile Safari/537.36",
        "Mozilla/5.0 (Linux; Android 12; SM-G9960) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/109.0.0.0 Mobile Safari/537.36",
        "Mozilla/5.0 (Linux; Android 13; 2209129SC) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/112.0.0.0 Mobile Safari/537.36",
        "Mozilla/5.0 (Linux; Android 12; M2012K11AC) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/107.0.0.0 Mobile Safari/537.36",
        "Mozilla/5.0 (Linux; Android 12; ELS-AN00) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/108.0.0.0 Mobile Safari/537.36",
        "Mozilla/5.0 (Linux; Android 11; NOH-AN00) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/106.0.0.0 Mobile Safari/537.36",
        "Mozilla/5.0 (Linux; Android 12; CPH2271) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/111.0.0.0 Mobile Safari/537.36",
        "Mozilla/5.0 (Linux; Android 12; V2169A) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/110.0.0.0 Mobile Safari/537.36",
    ])


def build_headers(session_ua: str = None, referer: str = None) -> dict:
    """【风控点3】构建模拟安卓APP请求头（字段顺序随机）"""
    ua = session_ua or rand_ua()
    base = {
        "User-Agent":      ua,
        "Accept":          "application/json, text/javascript, */*; q=0.01",
        "Accept-Language": random.choice([
            "zh-CN,zh;q=0.9",
            "zh-CN,zh;q=0.9,en;q=0.8",
            "zh-CN,zh-TW;q=0.9,zh;q=0.8",
        ]),
        "Accept-Encoding": "gzip, deflate, br",
        "Connection":      "keep-alive",
        "X-Requested-With": "XMLHttpRequest",
    }
    if referer:
        base["Referer"] = referer
    if random.random() > 0.5:
        base["Sec-Fetch-Site"] = "same-origin"
        base["Sec-Fetch-Mode"] = "cors"
        base["Sec-Fetch-Dest"] = "empty"
    keys = list(base.keys())
    random.shuffle(keys)
    return {k: base[k] for k in keys}


# ─────────────────────────────────────────────
#  ██  持久化工具
# ─────────────────────────────────────────────

def save_last_seat(seat_id: str, segment_id: str) -> None:
    path = CONFIG["last_seat_file"]
    record = {
        "seat_id":    seat_id,
        "segment_id": segment_id,
        "saved_at":   datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    with open(path, "w", encoding="utf-8") as f:
        json.dump(record, f, ensure_ascii=False, indent=2)
    log.info(f"已记录历史座位: 座位={seat_id}, 区域={segment_id} → {path}")


def load_last_seat() -> dict | None:
    path = CONFIG["last_seat_file"]
    if not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            record = json.load(f)
        log.info(
            f"历史座位: 座位={record.get('seat_id')} "
            f"区域={record.get('segment_id')} "
            f"(上次: {record.get('saved_at')})"
        )
        return record
    except Exception as e:
        log.warning(f"读取历史座位失败: {e}")
        return None


def load_cookies() -> dict:
    path = CONFIG["cookie_file"]
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {}


def _cookiejar_to_dict(jar) -> dict:
    """
    安全地将 RequestsCookieJar 转为 {name: value} 字典
    dict(jar) 遇同名JSESSIONID等会抛 CookieConflictError，必须手动遍历
    """
    result = {}
    for cookie in jar:
        key = cookie.name
        # 同名cookie取 domain 更具体的（更短通常=更广），或直接覆盖
        if key in result:
            existing_domain = cookie.domain or ""
            existing_path    = cookie.path or ""
            # 保留 path 更长的（更精确匹配）
            if (cookie.path or "") > existing_path or (cookie.domain or "") > existing_domain:
                result[key] = cookie.value
        else:
            result[key] = cookie.value
    return result


def save_cookies(cookies) -> None:
    """持久化Cookie，自动处理RequestsCookieJar同名校验"""
    path = CONFIG["cookie_file"]
    # 如果传入的是 RequestsCookieJar，先安全转换
    if hasattr(cookies, "__iter__") and not isinstance(cookies, dict):
        cookies = _cookiejar_to_dict(cookies)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(cookies, f, ensure_ascii=False, indent=2)
    log.info(f"Cookie已保存至 {path}")


def send_wxpusher(title: str, content: str) -> None:
    wx = CONFIG["wxpusher"]
    if not wx.get("enabled"):
        return
    try:
        payload = {
            "appToken": wx["app_token"], "content": content,
            "summary": title, "contentType": 1, "uids": [wx["uid"]],
        }
        r = requests.post(
            "https://wxpusher.zjiecode.com/api/send/message",
            json=payload, timeout=10
        )
        log.info(f"微信推送: {r.json().get('msg', '未知')}")
    except Exception as e:
        log.warning(f"微信推送失败: {e}")


def popup_notify(title: str, message: str) -> None:
    log.info(f"[通知] {title}: {message}")
    try:
        if sys.platform == "win32":
            import ctypes
            ctypes.windll.user32.MessageBoxW(
                0, message, title, 0x00000040 | 0x00001000
            )
    except Exception:
        pass


# ─────────────────────────────────────────────
#  ██  验证码识别
# ─────────────────────────────────────────────

class CaptchaSolver:
    def __init__(self):
        log.info("初始化OCR引擎（ddddocr）...")
        self.ocr = ddddocr.DdddOcr(show_ad=False)
        log.info("OCR引擎就绪")

    def solve_from_bytes(self, img_bytes: bytes) -> str:
        try:
            result = self.ocr.classification(img_bytes)
            return result.replace(" ", "").strip().upper()
        except Exception as e:
            log.error(f"OCR失败: {e}")
            return ""

    def solve_from_url(self, url: str, session: requests.Session) -> str:
        try:
            human_sleep(0.5, 1.2)
            resp = session.get(url, timeout=10)
            if resp.status_code != 200:
                log.warning(f"下载验证码失败: {resp.status_code}")
                return ""
            if log.level <= logging.DEBUG:
                debug_path = f"captcha_{int(time.time())}.png"
                with open(debug_path, "wb") as f:
                    f.write(resp.content)
            result = self.solve_from_bytes(resp.content)
            log.info(f"OCR: {result}")
            return result
        except Exception as e:
            log.error(f"验证码异常: {e}")
            return ""


# ─────────────────────────────────────────────
#  ██  预约时间校验器
# ─────────────────────────────────────────────

class BookingTimeValidator:
    """
    【v2.0】预约时间窗口校验
    从图书馆规则中解析开放时间和预约窗口，判断当前是否可以操作
    """

    def __init__(self, rules: dict):
        # rules 来自 get_library_rules() 的返回
        self.rules = rules
        self.open_start, self.open_end   = self._parse_time_range(rules.get("open_time", ""))
        self.book_start, self.book_end   = self._parse_time_range(rules.get("booking_window", ""))
        self.max_advance = rules.get("max_advance", 1)

    @staticmethod
    def _parse_time_range(text: str) -> tuple:
        """解析 "08:00-22:30" 格式的时间段"""
        if not text or "-" not in text:
            return None, None
        try:
            parts = text.replace("：", ":").strip().split("-")
            s = datetime.time.fromisoformat(parts[0].strip())
            e = datetime.time.fromisoformat(parts[1].strip())
            return s, e
        except Exception:
            return None, None

    def can_book_now(self) -> tuple[bool, str]:
        """
        检查当前时间是否在可预约时段内
        返回 (是否可预约, 原因说明)
        """
        now = datetime.datetime.now()
        current_time = now.time()

        # 检查1: 是否在图书馆开放时间内
        if self.open_start and self.open_end:
            if not (self.open_start <= current_time <= self.open_end):
                return False, f"当前时间 {current_time.strftime('%H:%M')} 不在图书馆开放时间 "
                f"{self.open_start.strftime('%H:%M')} - {self.open_end.strftime('%H:%M')} 内"

        # 检查2: 是否在预约窗口内
        if self.book_start and self.book_end:
            if not (self.book_start <= current_time <= self.book_end):
                return False, f"当前时间 {current_time.strftime('%H:%M')} 不在预约窗口 "
                f"{self.book_start.strftime('%H:%M')} - {self.book_end.strftime('%H:%M')} 内"

        # 检查3: 提前预约天数是否合规
        target_date = datetime.date.today() + datetime.timedelta(days=CONFIG["target"]["date_offset"])
        max_date = datetime.date.today() + datetime.timedelta(days=self.max_advance)
        if target_date > max_date:
            return False, (
                f"目标日期 {target_date} 超出最大提前预约天数 "
                f"({self.max_advance}天，最远可预约 {max_date})"
            )

        return True, ""

    def summary(self) -> str:
        lines = []
        if self.open_start and self.open_end:
            lines.append(f"  开放时间: {self.open_start.strftime('%H:%M')} - {self.open_end.strftime('%H:%M')}")
        if self.book_start and self.book_end:
            lines.append(f"  预约窗口: {self.book_start.strftime('%H:%M')} - {self.book_end.strftime('%H:%M')}")
        if self.max_advance:
            lines.append(f"  最多提前: {self.max_advance} 天")
        if not lines:
            lines.append("  （未能解析预约规则，跳过时间校验）")
        return "\n".join(lines)


# ─────────────────────────────────────────────
#  ██  主控类
# ─────────────────────────────────────────────

class LibrarySeatGrabber:
    """
    流程：交互登录 → 检测学校 → 拉取规则 → 预热 → 抢座 → 通知
    """

    def __init__(self, cfg: dict):
        self.ua = rand_ua()
        self.session = requests.Session()
        self.session.verify = True
        self.captcha_solver = CaptchaSolver()
        self.logged_in = False
        self.ban_backoff = cfg["risk_control"]["ban_backoff_base"]
        self.validator: BookingTimeValidator | None = None

        saved_cookies = load_cookies()
        if saved_cookies:
            try:
                self.session.cookies.update(saved_cookies)
                log.info(f"已加载Cookie（{len(saved_cookies)}个字段）")
            except Exception as e:
                # JSESSIONID同名冲突 → 删除旧文件重新登录
                log.warning(f"Cookie加载失败（{e}），已自动清除旧Cookie")
                try:
                    os.remove(CONFIG["cookie_file"])
                except Exception:
                    pass

    # ── 请求封装 ──────────────────────────────

    def _get(self, url: str, params: dict = None, referer: str = None,
             retry: int = None) -> requests.Response | None:
        rc = CONFIG["risk_control"]
        max_retry = retry if retry is not None else rc["max_retry"]
        for attempt in range(max_retry):
            try:
                headers = build_headers(self.ua, referer)
                human_sleep()
                resp = self.session.get(url, params=params, headers=headers, timeout=15)
                if resp.status_code == 403:
                    backoff = self.ban_backoff * (2 ** attempt)
                    log.warning(f"403，退避 {backoff}s ({attempt+1}/{max_retry})")
                    time.sleep(backoff)
                    continue
                if resp.status_code == 302:
                    log.warning("Cookie失效")
                    self.logged_in = False
                    return None
                if "请完成安全验证" in resp.text:
                    log.warning("触发安全验证，暂停60s")
                    time.sleep(60)
                    continue
                return resp
            except requests.exceptions.ConnectionError:
                log.warning(f"网络错误，3s后重试 ({attempt+1}/{max_retry})")
                time.sleep(3)
            except requests.exceptions.Timeout:
                log.warning(f"超时 ({attempt+1}/{max_retry})")
                time.sleep(2)
            except Exception as e:
                log.error(f"异常: {e}")
                time.sleep(3)
        log.error(f"GET {url} 达到最大重试")
        return None

    def _post(self, url: str, data: dict = None, json_data: dict = None,
              referer: str = None, retry: int = None) -> requests.Response | None:
        rc = CONFIG["risk_control"]
        max_retry = retry if retry is not None else rc["max_retry"]
        for attempt in range(max_retry):
            try:
                headers = build_headers(self.ua, referer)
                if data or json_data:
                    headers["Content-Type"] = "application/x-www-form-urlencoded"
                human_sleep()
                resp = self.session.post(
                    url, data=data, json=json_data, headers=headers, timeout=15
                )
                if resp.status_code == 403:
                    backoff = self.ban_backoff * (2 ** attempt)
                    log.warning(f"POST 403，退避 {backoff}s ({attempt+1}/{max_retry})")
                    time.sleep(backoff)
                    continue
                if "请完成安全验证" in resp.text:
                    log.warning("POST 触发安全验证，暂停60s")
                    time.sleep(60)
                    continue
                return resp
            except Exception as e:
                log.error(f"POST异常 ({attempt+1}/{max_retry}): {e}")
                time.sleep(3)
        return None

    # ── 登录 ──────────────────────────────────

    def login(self) -> bool:
        phone    = CONFIG["phone"]
        password = CONFIG["password"]
        log.info("开始登录学习通...")
        for attempt in range(3):
            log.info(f"登录尝试 {attempt + 1}/3")
            captcha_url = f"{API['captcha']}?{int(time.time() * 1000)}"
            captcha_code = self.captcha_solver.solve_from_url(captcha_url, self.session)
            if not captcha_code:
                log.warning("验证码识别失败，重试...")
                time.sleep(1)
                continue
            log.info(f"验证码: {captcha_code}")

            login_params = {
                "phone": phone, "password": password, "captcha": captcha_code,
                "t": True, "fid": "-1", "uname": phone,
                "loginType": "1", "verifycode": captcha_code,
            }
            param_keys = list(login_params.keys())
            random.shuffle(param_keys)
            shuffled = {k: login_params[k] for k in param_keys}

            resp = self._post(
                API["login"], data=shuffled,
                referer="https://passport2.chaoxing.com/login", retry=2
            )
            if resp is None:
                continue
            try:
                result = resp.json()
                if result.get("status") is True or result.get("mes") == "success":
                    log.info("✅ 登录成功")
                    save_cookies(self.session.cookies)  # 安全转换由save_cookies内部处理
                    self.logged_in = True
                    return True
                elif "验证码" in str(result.get("mes", "")):
                    log.warning("验证码错误，重试...")
                    human_sleep(1, 2)
                    continue
                else:
                    msg = result.get("mes", "未知")
                    log.error(f"登录失败: {msg}")
                    if "密码" in msg or "账号" in msg:
                        log.critical("账号或密码错误！")
                        return False
            except json.JSONDecodeError:
                if "欢迎" in resp.text or "chaoxing.com" in resp.url:
                    log.info("✅ 登录成功（HTML响应）")
                    save_cookies(self.session.cookies)
                    self.logged_in = True
                    return True
        log.error("登录失败")
        return False

    # ── 自动检测学校 ──────────────────────────

    def detect_school(self) -> str | None:
        """
        【v2.0】登录后从学习通用户页面提取学校名称
        尝试多个可能的接口/页面
        """
        log.info("正在自动检测所属学校...")

        # 方法1: 从个人中心页面解析
        resp = self._get("https://i.chaoxing.com/base", referer=API["home"])
        if resp and resp.status_code == 200:
            text = resp.text
            # 常见字段: schoolName, orgName, unitName
            import re
            for key in [r'"schoolName"\s*:\s*"([^"]+)"',
                        r'"orgName"\s*:\s*"([^"]+)"',
                        r'"unitName"\s*:\s*"([^"]+)"',
                        r'"school"\s*:\s*"([^"]+)"',
                        r'学校[：:]\s*([^<\s]+)']:
                m = re.search(key, text)
                if m:
                    school = m.group(1).strip()
                    if school and len(school) > 1 and school not in ("null", "undefined"):
                        log.info(f"检测到学校: {school}")
                        CONFIG["school"]["name"] = school
                        save_config(CONFIG)
                        return school

        # 方法2: API接口
        resp2 = self._get(API["school_list"])
        if resp2 and resp2.status_code == 200:
            try:
                data = resp2.json()
                schools = data.get("data", [])
                if isinstance(schools, list) and schools:
                    # 优先取当前活跃的学校
                    for s in schools:
                        if s.get("active"):
                            school = s.get("schoolName", "") or s.get("name", "")
                            if school:
                                log.info(f"检测到学校(API): {school}")
                                CONFIG["school"]["name"] = school
                                save_config(CONFIG)
                                return school
                    # 没有active标记则取第一个
                    first = schools[0]
                    school = first.get("schoolName", "") or first.get("name", "")
                    if school:
                        log.info(f"检测到学校(API): {school}")
                        CONFIG["school"]["name"] = school
                        save_config(CONFIG)
                        return school
            except Exception:
                pass

        log.warning("未能自动检测到学校名称，将使用通用模式")
        return None

    # ── 拉取图书馆规则 ────────────────────────

    def get_library_rules(self) -> dict:
        """
        【v2.0】从超星办公平台拉取图书馆预约规则
        返回规则字典：open_time, booking_window, max_advance, rules_text
        """
        log.info("正在拉取图书馆预约规则...")

        rules = CONFIG.get("library_rules", {})

        # 请求图书馆信息接口
        resp = self._get(API["lib_rules"], referer=API["lib_home"])
        if resp and resp.status_code == 200:
            try:
                data = resp.json()
                if data.get("status") == 200 or data.get("success"):
                    info = data.get("data", {})
                    # 开放时间
                    open_time = info.get("openTime", "") or info.get("libraryInfo", {}).get("openTime", "")
                    # 预约窗口
                    book_time = info.get("bookTime", "") or info.get("libraryInfo", {}).get("bookTime", "")
                    # 最大提前天数
                    max_adv = info.get("maxBookDay", 1) or info.get("libraryInfo", {}).get("maxBookDay", 1)
                    # 规则文本
                    rules_text = info.get("rules", "") or info.get("ruleText", "")

                    rules["open_time"]      = open_time or rules.get("open_time", "")
                    rules["booking_window"] = book_time or rules.get("booking_window", "")
                    rules["max_advance"]    = int(max_adv) if max_adv else rules.get("max_advance", 1)
                    rules["rules_text"]     = rules_text

                    log.info(f"图书馆规则: 开放={rules['open_time']}, "
                             f"预约窗口={rules['booking_window']}, "
                             f"最多提前={rules['max_advance']}天")
                else:
                    log.warning(f"获取规则失败: {data.get('msg', '')}")
            except Exception as e:
                log.warning(f"解析规则异常: {e}")

        # 如果API没拉到，尝试从页面解析
        if not rules.get("open_time") or not rules.get("booking_window"):
            resp2 = self._get(API["lib_home"])
            if resp2:
                import re
                text = resp2.text
                # 尝试从页面中提取规则文本
                ot = re.search(r'开放时间[：:]\s*([^\s<]+)', text)
                bw = re.search(r'预约时间[：:]\s*([^\s<]+)', text)
                if ot:
                    rules["open_time"] = ot.group(1).strip()
                if bw:
                    rules["booking_window"] = bw.group(1).strip()

        # 持久化
        CONFIG["library_rules"] = rules
        save_config(CONFIG)

        return rules

    # ── Cookie预热 ────────────────────────────

    def warmup_cookies(self) -> None:
        log.info("预热Cookie（模拟浏览行为）...")
        steps = [
            ("首页",     API["home"]),
            ("个人中心", API["profile"]),
            ("图书馆",   API["lib_home"]),
        ]
        for name, url in steps:
            log.info(f"  → {name}")
            resp = self._get(url)
            if resp:
                log.debug(f"    {name} ✓")
            human_sleep(2.0, 5.0)
        log.info("预热完成")

    # ── 座位查询 ──────────────────────────────

    def get_seat_list(self, segment_id: str, date_str: str) -> list:
        log.info(f"查询座位 segment={segment_id} date={date_str}")
        params = {"segmentId": segment_id, "day": date_str, "_": int(time.time() * 1000)}
        resp = self._get(API["seat_list"], params=params, referer=API["lib_home"])
        if resp is None:
            return []
        try:
            data = resp.json()
            if data.get("status") == 200 or data.get("success"):
                seats = data.get("data", {}).get("seatInfoList", [])
                log.info(f"获取到 {len(seats)} 个座位")
                return seats
            else:
                log.warning(f"获取失败: {data.get('msg', '')}")
                return []
        except Exception as e:
            log.error(f"解析失败: {e}")
            return []

    def get_all_segments(self) -> list[dict]:
        """
        【v2.0】获取该图书馆所有可用区域/楼层
        返回: [{"id": "1234", "name": "一楼阅览室"}, ...]
        """
        log.info("获取图书馆所有区域...")
        resp = self._get(API["lib_index"], referer=API["lib_home"])
        if resp is None:
            return []
        try:
            data = resp.json()
            if data.get("status") == 200:
                segments = data.get("data", {}).get("segmentList", [])
                log.info(f"发现 {len(segments)} 个区域")
                for seg in segments:
                    log.info(f"  [{seg.get('segmentId', seg.get('id'))}] {seg.get('segmentName', seg.get('name', '未知'))}")
                return segments
        except Exception as e:
            log.warning(f"获取区域列表失败: {e}")
        return []

    # ── 抢座 ──────────────────────────────────

    def grab_seat(self, seat_id: str, segment_id: str, date_str: str) -> bool:
        log.info(f"尝试预约: seat={seat_id} segment={segment_id} date={date_str}")
        params = {"seatId": seat_id, "segmentId": segment_id, "day": date_str, "t": int(time.time() * 1000)}
        keys = list(params.keys())
        random.shuffle(keys)
        params = {k: params[k] for k in keys}

        resp = self._post(API["seat_lock"], data=params, referer=API["lib_home"])
        if resp is None:
            return False
        try:
            result = resp.json()
            if (result.get("status") == 200 or result.get("success") is True
                    or "成功" in str(result.get("msg", "")) or "预约成功" in resp.text):
                log.info(f"🎉 座位 {seat_id} 预约成功！")
                save_last_seat(seat_id, segment_id)
                return True
            msg = result.get("msg", "") or result.get("message", "") or ""
            if "已被预约" in msg or "不可用" in msg:
                log.info(f"座位 {seat_id} 已被占用")
                return False
            elif "登录" in msg or "未登录" in msg:
                log.warning("登录态失效")
                self.logged_in = False
                return False
            elif "时间" in msg or "不在" in msg or "允许" in msg:
                log.warning(f"预约时间违规: {msg}")
                return False
            else:
                log.warning(f"预约失败: {msg}")
                return False
        except Exception as e:
            log.error(f"解析失败: {e}")
            return False

    # ── 主流程 ────────────────────────────────

    def run_with_auto_detect(self) -> bool:
        """
        【v2.0】自动模式：检测学校 → 拉规则 → 选区域 → 抢座
        返回 True = 成功 / False = 需要用户指定参数
        """
        log.info("=" * 60)
        log.info(f"🚀 开始抢座 | {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
        school = CONFIG["school"].get("name", "") or "未知学校"
        log.info(f"当前学校: {school}")
        log.info("=" * 60)

        # Step1: 登录
        if not self.logged_in:
            if not self.login():
                return False
            human_sleep(2, 4)

        # Step2: 检测学校（首次或未检测到时）
        if not CONFIG["school"].get("name"):
            self.detect_school()

        # Step3: 预热
        self.warmup_cookies()

        # Step4: 拉取规则
        rules = self.get_library_rules()
        self.validator = BookingTimeValidator(rules)
        log.info("预约规则:\n" + self.validator.summary())

        # 【v2.0 关键】检查是否在可预约时段
        can_book, reason = self.validator.can_book_now()
        if not can_book:
            log.warning(f"⛔ 当前不可预约: {reason}")
            print(f"\n{'='*50}")
            print(f"  ⚠️  当前不在可预约时间范围内")
            print(f"  {reason}")
            print(f"{'='*50}\n")
            popup_notify("预约暂停", reason)
            return False

        # Step5: 确定目标区域
        target = CONFIG["target"]
        segment_id = target.get("segment_id", "")

        if not segment_id:
            # 尝试从历史记录获取
            last = load_last_seat()
            if last:
                segment_id = last.get("segment_id", "")
                log.info(f"从历史记录恢复区域: {segment_id}")

        if not segment_id:
            # 自动获取可用区域
            segments = self.get_all_segments()
            if not segments:
                log.error("无法获取图书馆区域列表，请在 config.json 中手动填写 target.segment_id")
                return False

            print("\n请选择预约区域:")
            for i, seg in enumerate(segments, 1):
                sid = seg.get("segmentId", seg.get("id", "?"))
                name = seg.get("segmentName", seg.get("name", "未知"))
                print(f"  {i}. [{sid}] {name}")

            try:
                choice = input(f"输入序号 (1-{len(segments)}): ").strip()
                idx = int(choice) - 1
                seg = segments[idx]
                segment_id = str(seg.get("segmentId", seg.get("id")))
                CONFIG["target"]["segment_id"] = segment_id
                save_config(CONFIG)
                log.info(f"已选择区域: {segment_id}")
            except (ValueError, IndexError):
                log.error("无效选择")
                return False

        # Step6: 计算日期
        offset = target.get("date_offset", 1)
        target_date = datetime.date.today() + datetime.timedelta(days=offset)
        date_str = target_date.strftime("%Y-%m-%d")
        log.info(f"目标日期: {date_str}")

        # Step7: 抢座
        priority_seats = list(target.get("seat_ids", []))
        # 历史座位置顶
        last = load_last_seat()
        if last and last.get("seat_id") and last.get("segment_id") == segment_id:
            ls = last["seat_id"]
            if ls in priority_seats:
                priority_seats.remove(ls)
            priority_seats.insert(0, ls)
            log.info(f"历史座位 {ls} 已置顶")

        if priority_seats:
            for sid in priority_seats:
                if self.grab_seat(sid, segment_id, date_str):
                    msg = f"预约成功: 座位 {sid}\n区域: {segment_id}\n日期: {date_str}\n学校: {school}"
                    popup_notify("抢座成功！", msg)
                    send_wxpusher("抢座成功！", msg)
                    return True
                human_sleep(CONFIG["risk_control"]["poll_interval"],
                            CONFIG["risk_control"]["poll_interval"] * 1.5)
            log.warning("优先座位全被占用，开始遍历...")

        # 遍历可用座位
        seats = self.get_seat_list(segment_id, date_str)
        available = [s for s in seats if s.get("status") == 0]
        log.info(f"可用座位: {len(available)} 个")
        if not available:
            log.warning("无可用座位")
            return False

        for seat in available:
            sid = str(seat.get("id", ""))
            if not sid:
                continue
            if self.grab_seat(sid, segment_id, date_str):
                msg = f"预约成功: 座位 {sid}\n区域: {segment_id}\n日期: {date_str}\n学校: {school}"
                popup_notify("抢座成功！", msg)
                send_wxpusher("抢座成功！", msg)
                return True
            human_sleep(CONFIG["risk_control"]["poll_interval"],
                        CONFIG["risk_control"]["poll_interval"] * 1.5)

        log.warning("本次未抢到座位")
        return False

    def skip_validation_run(self) -> None:
        """
        绕过时间校验强制执行（用户确认后使用）
        """
        print("\n⚠️  当前不在预约时间范围内，但已强制继续。")
        print("    这可能无法成功预约，仅用于调试/测试。\n")
        self.run_grab_legacy()

    def run_grab_legacy(self) -> None:
        """兼容旧版逻辑（不校验时间）"""
        log.info("=" * 60)
        log.info(f"🚀 抢座流程 | {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
        log.info("=" * 60)

        if not self.logged_in:
            if not self.login():
                return
            human_sleep(2, 4)

        self.warmup_cookies()

        target = CONFIG["target"]
        offset = target.get("date_offset", 1)
        date_str = (datetime.date.today() + datetime.timedelta(days=offset)).strftime("%Y-%m-%d")
        log.info(f"目标日期: {date_str}")

        segment_id = target.get("segment_id", "")
        if not segment_id:
            log.error("未设置 segment_id，请在 config.json 中填写")
            return

        priority_seats = list(target.get("seat_ids", []))
        last = load_last_seat()
        if last and last.get("segment_id") == segment_id:
            ls = last["seat_id"]
            if ls in priority_seats:
                priority_seats.remove(ls)
            priority_seats.insert(0, ls)

        if priority_seats:
            for sid in priority_seats:
                if self.grab_seat(sid, segment_id, date_str):
                    school = CONFIG["school"].get("name", "")
                    msg = f"预约成功: {sid}\n区域: {segment_id}\n日期: {date_str}\n学校: {school}"
                    popup_notify("抢座成功！", msg)
                    send_wxpusher("抢座成功！", msg)
                    return
                human_sleep(CONFIG["risk_control"]["poll_interval"],
                            CONFIG["risk_control"]["poll_interval"] * 1.5)

        seats = self.get_seat_list(segment_id, date_str)
        available = [s for s in seats if s.get("status") == 0]
        for seat in available:
            sid = str(seat.get("id", ""))
            if not sid:
                continue
            if self.grab_seat(sid, segment_id, date_str):
                school = CONFIG["school"].get("name", "")
                msg = f"预约成功: {sid}\n区域: {segment_id}\n日期: {date_str}\n学校: {school}"
                popup_notify("抢座成功！", msg)
                send_wxpusher("抢座成功！", msg)
                return
            human_sleep(CONFIG["risk_control"]["poll_interval"],
                        CONFIG["risk_control"]["poll_interval"] * 1.5)

        log.warning("未抢到座位")

    def schedule_loop(self) -> None:
        """定时模式入口"""
        grab_time = CONFIG["grab_time"]
        log.info(f"定时抢座: 每天 {grab_time}")
        def job():
            t = threading.Thread(target=self.run_with_auto_detect, daemon=True)
            t.start()
        schedule.every().day.at(grab_time).do(job)
        log.info("调度器启动，等待触发... (Ctrl+C 退出)")
        while True:
            schedule.run_pending()
            time.sleep(1)


# ─────────────────────────────────────────────
#  ██  配置修改工具（交互菜单）
# ─────────────────────────────────────────────

def config_menu(cfg: dict) -> dict:
    """交互式修改配置"""
    while True:
        print(f"\n{'='*50}")
        print("  配置管理")
        print(f"{'='*50}")
        ph = cfg.get("phone", "")
        ph_masked = f"{ph[:3]}****{ph[-4:]}" if len(ph) > 7 else ph
        print(f"  1. 修改手机号      [{ph_masked}]")
        print(f"  2. 修改密码        [{'*'*len(cfg.get('password', '')) if cfg.get('password') else '未设置'}]")
        print(f"  3. 修改抢座时间    [{cfg.get('grab_time', '')}]")
        print(f"  4. 修改预约日期偏移 [{cfg['target'].get('date_offset', 1)} 天]")
        print(f"  5. 修改目标区域ID  [{cfg['target'].get('segment_id', '未设置')}]")
        print(f"  6. 修改优先座位    [{', '.join(cfg['target'].get('seat_ids', [])) or '遍历全部'}]")
        print(f"  7. 微信推送设置    [{'已启用' if cfg['wxpusher'].get('enabled') else '未启用'}]")
        print(f"  8. 显示当前完整配置")
        print(f"  0. 返回主菜单")
        print(f"{'='*50}")
        choice = input("选择 [0-8]: ").strip()

        if choice == "1":
            phone = input("新手机号: ").strip()
            if phone:
                cfg["phone"] = phone
                save_config(cfg)
                print("✅ 已更新")
        elif choice == "2":
            import getpass
            pwd = getpass.getpass("新密码: ").strip()
            if pwd:
                cfg["password"] = pwd
                save_config(cfg)
                print("✅ 已更新")
        elif choice == "3":
            t = input("抢座时间 (HH:MM:SS): ").strip()
            if t:
                cfg["grab_time"] = t
                save_config(cfg)
                print("✅ 已更新")
        elif choice == "4":
            try:
                d = int(input("提前天数 (0=今天, 1=明天): ").strip())
                cfg["target"]["date_offset"] = d
                save_config(cfg)
                print("✅ 已更新")
            except ValueError:
                print("❌ 无效数字")
        elif choice == "5":
            sid = input("区域ID: ").strip()
            if sid:
                cfg["target"]["segment_id"] = sid
                save_config(cfg)
                print("✅ 已更新")
        elif choice == "6":
            ids = input("优先座位ID（逗号分隔，空=遍历全部）: ").strip()
            cfg["target"]["seat_ids"] = [s.strip() for s in ids.split(",") if s.strip()]
            save_config(cfg)
            print("✅ 已更新")
        elif choice == "7":
            token = input("WxPusher AppToken (回车跳过): ").strip()
            uid   = input("WxPusher UID (回车跳过): ").strip()
            if token and uid:
                cfg["wxpusher"]["enabled"] = True
                cfg["wxpusher"]["app_token"] = token
                cfg["wxpusher"]["uid"] = uid
            else:
                cfg["wxpusher"]["enabled"] = False
            save_config(cfg)
            print("✅ 已更新")
        elif choice == "8":
            safe = dict(cfg)
            safe["password"] = "***" if safe.get("password") else ""
            print(json.dumps(safe, ensure_ascii=False, indent=2))
        elif choice == "0":
            return cfg


# ─────────────────────────────────────────────
#  ██  程序入口
# ─────────────────────────────────────────────

def main():
    global CONFIG
    CONFIG = load_config()

    # 交互输入账号
    CONFIG = interactive_setup(CONFIG)

    print()
    print("=" * 60)
    print("  学习通图书馆自动抢座  v2.0")
    print(f"  账号: {CONFIG['phone'][:3]}****")
    if CONFIG["school"].get("name"):
        print(f"  学校: {CONFIG['school']['name']}")
    print("=" * 60)

    while True:
        print(f"\n{'─'*40}")
        print("  1. 立即抢座（自动检测学校+规则）")
        print("  2. 定时抢座（每天在设定时间触发）")
        print("  3. 配置管理")
        print("  0. 退出")
        print(f"{'─'*40}")
        choice = input("选择 [0-3]: ").strip()

        if choice == "1":
            grabber = LibrarySeatGrabber(CONFIG)
            grabber.run_with_auto_detect()
            input("\n按回车返回菜单...")

        elif choice == "2":
            grabber = LibrarySeatGrabber(CONFIG)
            grabber.schedule_loop()

        elif choice == "3":
            CONFIG = config_menu(CONFIG)

        elif choice == "0":
            print("再见！")
            sys.exit(0)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n用户中断")
        sys.exit(0)
    except Exception as e:
        log.critical(f"异常: {e}")
        traceback.print_exc()
        input("出错，按回车退出...")
        sys.exit(1)
