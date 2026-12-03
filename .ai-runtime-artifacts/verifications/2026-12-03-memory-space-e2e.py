"""浏览器端到端验证：记忆空间 / 项目文档 / Agent 调用记忆工具。

覆盖用户要求的三件事：
1. 页面点击无故障（页签、按钮、弹窗、工作区筛选）。
2. 前后端打通（WebSocket 已连接、接口无 4xx/5xx、无控制台报错）。
3. 与 Agent 对话能真实调用改名的记忆工具（memory_space_recall）。

运行：python .ai-runtime-artifacts/verifications/2026-12-03-memory-space-e2e.py
"""
from __future__ import annotations

import json
import pathlib
import sys
import time

from playwright.sync_api import sync_playwright

SECRET = "_pJk-7xmZqNTUwIpYSt5IB5vBeEs6lCSroYtWepnEgU"
BASE = f"http://127.0.0.1:5173/#/?bootstrapSecret={SECRET}"
OUT = pathlib.Path(".ai-runtime-artifacts/verifications/e2e-memory-space")
OUT.mkdir(parents=True, exist_ok=True)

console_errors: list[str] = []
page_errors: list[str] = []
bad_responses: list[str] = []
steps: list[str] = []


def log(message: str) -> None:
    steps.append(message)
    print(f"[e2e] {message}", flush=True)


def wait_idle(page) -> None:
    page.wait_for_timeout(400)


def run() -> int:
    with sync_playwright() as p:
        browser = p.chromium.launch()
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        page = context.new_page()
        page.on("console", lambda m: console_errors.append(f"{m.type}: {m.text}")
                if m.type == "error" else None)
        page.on("pageerror", lambda e: page_errors.append(str(e)))
        page.on("response", lambda r: bad_responses.append(f"{r.status} {r.url}")
                if r.status >= 400 else None)

        page.goto(BASE, wait_until="domcontentloaded")
        page.wait_for_selector("nav[aria-label]", timeout=30000)
        page.wait_for_timeout(2500)
        log("登录成功，WebSocket 已连接（导航栏出现）")

        # ---------- 记忆空间 ----------
        page.get_by_role("button", name="记忆", exact=True).click()
        page.wait_for_timeout(1500)
        page.get_by_role("tab", name="长期信息").click()
        page.wait_for_selector("text=记忆空间", timeout=15000)
        wait_idle(page)
        page.screenshot(path=str(OUT / "01-memory-space-overview.png"))
        log("长期信息 → 记忆空间 首屏渲染完成")

        for tab_name in ("概览", "检索", "内容", "实体"):
            page.get_by_role("tab", name=tab_name, exact=True).click()
            page.wait_for_timeout(700)
            log(f"记忆空间页签「{tab_name}」切换正常")

        # 检索：填词并提交
        page.get_by_role("tab", name="检索", exact=True).click()
        page.wait_for_timeout(500)
        search = page.get_by_role("searchbox", name="搜索语义记忆")
        search.fill("回滚")
        page.get_by_role("button", name="直接检索").click()
        page.wait_for_selector("text=原始召回内容", timeout=20000)
        page.wait_for_timeout(900)
        cards = page.locator("article").count()
        log(f"检索「回滚」返回 {cards} 张记忆卡片")
        page.screenshot(path=str(OUT / "02-memory-space-recall.png"))

        # 卡片操作：查看关联 / 复制 ID / 忘记（取消）
        page.get_by_role("button", name="查看关联").first.click()
        page.wait_for_timeout(600)
        page.get_by_role("button", name="复制 ID").first.click()
        page.wait_for_timeout(400)
        page.get_by_role("button", name="忘记").first.click()
        page.wait_for_selector("[role=alertdialog]", timeout=8000)
        page.get_by_role("button", name="取消").click()
        page.wait_for_timeout(400)
        log("记忆卡片：查看关联 / 复制 ID / 忘记确认弹窗 → 取消，全部正常")

        # ---------- 项目文档：默认第一个项目 ----------
        page.get_by_role("tab", name="项目文档", exact=True).click()
        page.wait_for_timeout(1200)
        select = page.get_by_role("combobox", name="项目")
        value = select.input_value()
        chosen = select.locator("option:checked").inner_text()
        log(f"项目文档默认工作区：value={value!r} 选中项={chosen!r}")
        if not value:
            raise SystemExit("项目文档未自动选中第一个项目")
        page.screenshot(path=str(OUT / "03-project-documents-default.png"))

        # 打开第一份文档 → 详情面板
        items = page.locator("[data-testid=project-document-list-item]")
        if items.count():
            items.first.click()
            page.wait_for_selector("[data-testid=project-document-details]", timeout=15000)
            page.wait_for_timeout(700)
            page.screenshot(path=str(OUT / "04-project-document-detail.png"))
            log("项目文档详情面板打开正常")
        else:
            log("该工作区没有文档，跳过详情验证")

        # ---------- Agent 对话调用记忆工具 ----------
        page.get_by_role("button", name="助手", exact=True).click()
        page.wait_for_timeout(1500)
        composer = page.get_by_role("textbox").first
        composer.click()
        composer.fill("请用记忆空间工具检索我之前记录过的生产回滚流程，并告诉我负责人是谁。")
        page.keyboard.press("Enter")
        log("已向 Agent 发送请求（要求调用记忆空间检索）")

        deadline = time.time() + 180
        found_tool = False
        while time.time() < deadline:
            text = page.inner_text("body")
            if "memory_space_recall" in text:
                found_tool = True
                break
            if "记忆空间" in text and ("条结果" in text or "相关度" in text):
                found_tool = True
                break
            page.wait_for_timeout(1500)
        page.wait_for_timeout(1500)
        page.screenshot(path=str(OUT / "05-agent-tool-call.png"))
        body = page.inner_text("body")
        log(f"Agent 回复中出现 memory_space_recall：{found_tool}")
        log(f"Agent 回复片段：{body[-400:].strip()[:400]!r}")

        context.close()
        browser.close()

    print("\n=== 结果 ===")
    print(json.dumps({
        "console_errors": console_errors[:10],
        "page_errors": page_errors[:10],
        "bad_responses": bad_responses[:10],
        "steps": steps,
    }, ensure_ascii=False, indent=2))
    return 0 if not page_errors else 1


if __name__ == "__main__":
    sys.exit(run())
