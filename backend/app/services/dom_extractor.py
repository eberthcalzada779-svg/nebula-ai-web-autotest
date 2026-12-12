"""Playwright 多视图页面探测与 DOM 精简语义提取服务（DOM Distillation）。"""

import json
from pathlib import Path
from typing import Dict, Any, List, Optional
from playwright.sync_api import sync_playwright
from .page_guard import is_blocked_page

# 在浏览器端执行的高精简交互 DOM 提取脚本
_DOM_EXTRACT_JS = r"""
() => {
  const rawHtmlLen = document.documentElement ? document.documentElement.outerHTML.length : 0;
  const selector = 'a, button, input, textarea, select, [role="button"], [role="textbox"], [data-testid], .product-card, .toast-banner';
  const nodes = Array.from(document.querySelectorAll(selector));
  const elements = [];
  const seen = new Set();

  for (const el of nodes) {
    const style = window.getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0') {
      continue;
    }
    const tag = el.tagName.toLowerCase();
    const id = el.id || '';
    const testid = el.getAttribute('data-testid') || '';
    const name = el.getAttribute('name') || '';
    const type = el.getAttribute('type') || '';
    const placeholder = el.getAttribute('placeholder') || '';
    const ariaLabel = el.getAttribute('aria-label') || '';
    const role = el.getAttribute('role') || '';
    const rawText = (el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim().slice(0, 60);

    let suggested = '';
    if (testid) {
      suggested = `get_by_test_id("${testid}")`;
    } else if (id) {
      suggested = `locator("#${id}")`;
    } else if (placeholder) {
      suggested = `get_by_placeholder("${placeholder}")`;
    } else if (ariaLabel) {
      suggested = `get_by_label("${ariaLabel}")`;
    } else if ((tag === 'button' || tag === 'a') && rawText) {
      suggested = `get_by_role("${tag === 'a' ? 'link' : 'button'}", name="${rawText}")`;
    } else {
      const cls = (el.className && typeof el.className === 'string') ? el.className.trim().split(/\s+/).filter(Boolean).slice(0, 2).join('.') : '';
      suggested = cls ? `locator("${tag}.${cls}")` : `locator("${tag}")`;
    }

    const sig = `${tag}|${testid}|${id}|${placeholder}|${rawText}`;
    if (seen.has(sig)) continue;
    seen.add(sig);

    elements.push({
      tag,
      id,
      testid,
      name,
      type,
      placeholder,
      aria_label: ariaLabel,
      role,
      text: rawText,
      suggested_locator: suggested,
    });
    if (elements.length >= 160) break;
  }
  return {
    title: document.title || '',
    url: window.location.href,
    raw_html_bytes: rawHtmlLen,
    elements,
  };
}
"""


def probe_urls_dom(
    urls: List[str],
    timeout_sec: int = 25,
    viewport_width: int = 1280,
    viewport_height: int = 720,
    storage_state_path: str = "",
    scan_mall_modals: bool = False,
) -> Dict[str, Any]:
    """
    对一个或多个 URL 进行多视图 DOM 精简采集；
    若目标为内置星云演示商城且 scan_mall_modals=True，自动依次打开登录、购物车、订单、地址弹窗采集完整交互节点。
    """
    cleaned_urls = [u.strip() for u in urls if u and u.strip()]
    if not cleaned_urls:
        raise ValueError("至少需要提供一个有效的目标 URL")

    all_elements: List[Dict[str, Any]] = []
    pages_summary: List[Dict[str, Any]] = []
    blocked_pages: List[Dict[str, Any]] = []
    total_raw_bytes = 0

    ctx_kwargs: Dict[str, Any] = {
        "viewport": {"width": viewport_width, "height": viewport_height},
        "ignore_https_errors": True,
    }
    if storage_state_path and Path(storage_state_path).exists():
        ctx_kwargs["storage_state"] = storage_state_path

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            args=["--proxy-bypass-list=localhost;127.0.0.1;<-loopback>"],
        )
        try:
            context = browser.new_context(**ctx_kwargs)
            page = context.new_page()
            page.set_default_timeout(timeout_sec * 1000)

            for url in cleaned_urls:
                page.goto(url, wait_until="domcontentloaded")
                page.wait_for_timeout(450)
                snap = page.evaluate(_DOM_EXTRACT_JS)
                total_raw_bytes += int(snap.get("raw_html_bytes", 0))
                page_els = snap.get("elements", [])
                cur_url = snap.get("url", url)
                cur_title = snap.get("title", "")
                try:
                    body_excerpt = (page.locator("body").inner_text(timeout=1500) or "")[:600]
                except Exception:
                    body_excerpt = ""
                page_blocked, block_reason = is_blocked_page(
                    url=cur_url,
                    title=cur_title,
                    body_text=body_excerpt,
                    dom_elements=page_els,
                )
                if page_blocked:
                    blocked_pages.append({"requested_url": url, "final_url": cur_url, "title": cur_title, "reason": block_reason})
                for el in page_els:
                    el["view_name"] = cur_title or url
                all_elements.extend(page_els)
                pages_summary.append(
                    {
                        "url": cur_url,
                        "title": cur_title,
                        "raw_html_bytes": snap.get("raw_html_bytes", 0),
                        "element_count": len(page_els),
                        "is_blocked": page_blocked,
                        "blocked_reason": block_reason,
                    }
                )

                # 内置星云演示商城全视图联合扫描：自动打开隐藏的登录/购物车弹窗提取关键交互元素
                if scan_mall_modals and "/mall" in url:
                    for trigger_sel, view_label in [
                        ('[data-testid="nav-login-btn"], [data-testid="v2-signin-entry"]', "演示商城-登录弹窗"),
                        ('[data-testid="nav-cart-btn"], [data-testid="v2-bag-trigger"]', "演示商城-购物车弹窗"),
                        ('[data-testid="nav-address-btn"]', "演示商城-收货地址弹窗"),
                    ]:
                        try:
                            loc = page.locator(trigger_sel).first
                            if loc.count() > 0 and loc.is_visible():
                                loc.click(timeout=3000)
                                page.wait_for_timeout(250)
                                modal_snap = page.evaluate(_DOM_EXTRACT_JS)
                                for el in modal_snap.get("elements", []):
                                    el["view_name"] = view_label
                                    all_elements.append(el)
                                close_btn = page.locator(".modal:not(.hidden) .close-btn").first
                                if close_btn.count() > 0 and close_btn.is_visible():
                                    close_btn.click(timeout=2000)
                                    page.wait_for_timeout(150)
                        except Exception:
                            pass
            context.close()
        finally:
            browser.close()

    # 去重合并
    dedup: List[Dict[str, Any]] = []
    seen_keys = set()
    for el in all_elements:
        key = (el.get("testid"), el.get("id"), el.get("tag"), el.get("text"), el.get("placeholder"))
        if key in seen_keys:
            continue
        seen_keys.add(key)
        dedup.append(el)

    distilled_json_str = json.dumps(dedup, ensure_ascii=False)
    distilled_bytes = len(distilled_json_str.encode("utf-8"))
    compression_ratio = 0.0
    if total_raw_bytes > 0:
        compression_ratio = round(max(0.0, (1.0 - distilled_bytes / total_raw_bytes) * 100.0), 2)

    all_blocked = bool(pages_summary) and len(blocked_pages) == len(pages_summary)
    return {
        "pages": pages_summary,
        "elements": dedup,
        "element_count": len(dedup),
        "raw_html_bytes": total_raw_bytes,
        "distilled_bytes": distilled_bytes,
        "compression_ratio_percent": compression_ratio,
        "is_blocked": all_blocked,
        "any_blocked": len(blocked_pages) > 0,
        "blocked_pages": blocked_pages,
        "blocked_reason": blocked_pages[0]["reason"] if blocked_pages else "",
    }


def capture_interactive_storage_state(target_url: str, save_path: Path, wait_sec: int = 90) -> Dict[str, Any]:
    """
    第 29 项决策：弹出有头 Chromium 供用户手动完成目标网站登录（含验证码），
    用户关闭浏览器窗口或到达等待上限前自动捕获保存 Playwright storage_state.json。
    """
    save_path.parent.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        context = browser.new_context(viewport={"width": 1280, "height": 800}, ignore_https_errors=True)
        page = context.new_page()
        page.goto(target_url, wait_until="domcontentloaded")
        try:
            page.wait_for_event("close", timeout=wait_sec * 1000)
        except Exception:
            pass
        state = context.storage_state(path=str(save_path))
        browser.close()
    return {
        "saved_path": str(save_path),
        "cookie_count": len(state.get("cookies", [])),
        "origin_count": len(state.get("origins", [])),
    }
