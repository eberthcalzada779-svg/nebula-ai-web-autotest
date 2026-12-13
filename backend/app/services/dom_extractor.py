"""Playwright 多视图页面探测与 DOM 精简语义提取服务（DOM Distillation）。"""

import json
from pathlib import Path
from typing import Dict, Any, List, Optional
from urllib.parse import urlparse
from playwright.sync_api import sync_playwright
from .page_guard import is_blocked_page

# 在浏览器端执行的 100% 通用 WAI-ARIA + DOM 交互特征启发式精简提取脚本
# 严禁任何单一站点或特定 UI 框架硬编码；精确输出 visible / dup / expand_by / reveal_trigger_hint 元数据
_DOM_EXTRACT_JS = r"""
() => {
  const rawHtmlLen = document.documentElement ? document.documentElement.outerHTML.length : 0;
  const semanticSelector = [
    'a', 'button', 'input', 'textarea', 'select', 'summary',
    '[role="button"]', '[role="textbox"]', '[role="tab"]', '[role="option"]',
    '[role="menuitem"]', '[role="switch"]', '[role="checkbox"]',
    '[aria-expanded]', '[aria-haspopup]',
    '[data-testid]', '[data-value]', '[data-url]', '[data-action]',
    '[data-confirm]', '[data-cancel]', '[data-toggle]', '[data-dropdown]', '[tabindex]'
  ].join(', ');

  const isElVisible = (el) => {
    if (!el || el.nodeType !== 1) return false;
    if (el.hasAttribute('hidden')) return false;
    const style = window.getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0') {
      return false;
    }
    const rect = el.getBoundingClientRect ? el.getBoundingClientRect() : { width: 0, height: 0 };
    const tag = (el.tagName || '').toLowerCase();
    if (rect.width === 0 && rect.height === 0 && tag !== 'input') {
      return false;
    }
    return true;
  };

  const normText = (el) => ((el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim().slice(0, 60));

  const esc = (s) => String(s || '').replace(/\\/g, '\\\\').replace(/"/g, '\\"');

  const safeClassList = (el) => {
    if (!el.className || typeof el.className !== 'string') return [];
    return el.className.trim().split(/\s+/).filter((c) => c && /^[A-Za-z_-][A-Za-z0-9_-]*$/.test(c));
  };

  const hasInteractiveDataAttr = (el) => {
    if (!el || !el.attributes) return false;
    for (const attr of Array.from(el.attributes)) {
      const n = (attr.name || '').toLowerCase();
      if (!n.startsWith('data-')) continue;
      if (/^data-(v|react|emotion|styled|css|nuxt|astro|hk)-?/i.test(n)) continue;
      if (/^data-(value|url|href|action|confirm|cancel|toggle|dropdown|target|tab|id|key|index|page|type|status|cmd|event|click|role|open|select)/i.test(n)) {
        return true;
      }
      if (attr.value && String(attr.value).trim().length > 0 && String(attr.value).trim().length <= 64) {
        return true;
      }
    }
    return false;
  };

  const buildSuggestedLocator = (el, tag, id, testid, name, placeholder, ariaLabel, rawText) => {
    if (testid) return { loc: `get_by_test_id("${esc(testid)}")`, css: `[data-testid="${esc(testid)}"]`, kind: 'testid' };
    if (id) {
      const cssId = /^[A-Za-z_][A-Za-z0-9_-]*$/.test(id) ? `#${id}` : `[id="${esc(id)}"]`;
      return { loc: `locator("${esc(cssId)}")`, css: cssId, kind: 'css' };
    }
    if (placeholder) return { loc: `get_by_placeholder("${esc(placeholder)}")`, css: `[placeholder="${esc(placeholder)}"]`, kind: 'placeholder' };
    if (ariaLabel) return { loc: `get_by_label("${esc(ariaLabel)}")`, css: '', kind: 'label' };
    if ((tag === 'button' || tag === 'a') && rawText) {
      return { loc: `get_by_role("${tag === 'a' ? 'link' : 'button'}", name="${esc(rawText)}")`, css: '', kind: 'role' };
    }
    if (name) {
      const cssName = `${tag}[name="${esc(name)}"]`;
      return { loc: `locator("${esc(cssName)}")`, css: cssName, kind: 'css' };
    }
    const dataUrl = (el.getAttribute('data-url') || '').trim();
    const dataAction = (el.getAttribute('data-action') || '').trim();
    const dataValue = (el.getAttribute('data-value') || '').trim();
    if (dataAction) {
      const cssAttr = `${tag}[data-action="${esc(dataAction)}"]`;
      return { loc: `locator("${esc(cssAttr)}")`, css: cssAttr, kind: 'css' };
    }
    if (dataValue) {
      const cssAttr = `${tag}[data-value="${esc(dataValue)}"]`;
      return { loc: `locator("${esc(cssAttr)}")`, css: cssAttr, kind: 'css' };
    }
    if (dataUrl) {
      const cssAttr = `${tag}[data-url="${esc(dataUrl)}"]`;
      return { loc: `locator("${esc(cssAttr)}")`, css: cssAttr, kind: 'css' };
    }
    const cls = safeClassList(el).slice(0, 2).join('.');
    const baseCss = cls ? `${tag}.${cls}` : tag;
    if (rawText && ['li', 'span', 'div', 'label', 'summary', 'tr'].includes(tag)) {
      return { loc: `locator("${esc(baseCss)}").filter(has_text="${esc(rawText)}")`, css: baseCss, kind: 'filtered_css', filterText: rawText };
    }
    return { loc: `locator("${esc(baseCss)}")`, css: baseCss, kind: 'css' };
  };

  const countDuplicates = (el, spec) => {
    let matches = [];
    try {
      if (spec.kind === 'testid' || spec.kind === 'placeholder' || spec.kind === 'css') {
        if (spec.css) matches = Array.from(document.querySelectorAll(spec.css));
      } else if (spec.kind === 'filtered_css') {
        const candidates = spec.css ? Array.from(document.querySelectorAll(spec.css)) : [];
        matches = candidates.filter((m) => normText(m).includes(spec.filterText || ''));
      } else if (spec.kind === 'role') {
        const roleSel = el.tagName.toLowerCase() === 'a'
          ? 'a, [role="link"]'
          : 'button, [role="button"], input[type="button"], input[type="submit"]';
        const targetName = normText(el);
        matches = Array.from(document.querySelectorAll(roleSel)).filter((m) => {
          const mLabel = (m.getAttribute('aria-label') || '').trim();
          const mTxt = normText(m);
          return mTxt === targetName || mLabel === targetName;
        });
      } else if (spec.kind === 'label') {
        const lbl = (el.getAttribute('aria-label') || '').trim();
        matches = Array.from(document.querySelectorAll(`[aria-label="${esc(lbl)}"]`));
      }
    } catch (e) {
      matches = [el];
    }
    if (!matches.length || !matches.includes(el)) {
      matches = [el];
    }
    const dupTotal = matches.length;
    let visibleCount = 0;
    let dupVisibleIndex = -1;
    let hasHiddenAhead = false;
    let seenHiddenBeforeSelf = false;
    let firstIsHidden = dupTotal > 0 && !isElVisible(matches[0]);

    for (const m of matches) {
      const mVis = isElVisible(m);
      if (mVis) {
        if (m === el) {
          dupVisibleIndex = visibleCount;
          hasHiddenAhead = seenHiddenBeforeSelf;
        }
        visibleCount += 1;
      } else {
        if (m !== el) {
          seenHiddenBeforeSelf = true;
        }
      }
    }
    const multiMatchHasHidden = dupTotal > 1 && (firstIsHidden || hasHiddenAhead || visibleCount < dupTotal);
    return { dupTotal, dupVisibleIndex, visibleCount, hasHiddenAhead, multiMatchHasHidden, firstIsHidden };
  };

  const detectExpandBy = (el) => {
    let cur = el;
    let depth = 0;
    let hasExpandHint = false;
    let hasClickSignal = false;
    let hasHoverOnlySignal = false;

    while (cur && cur !== document.body && cur !== document.documentElement && depth < 6) {
      const tag = (cur.tagName || '').toLowerCase();
      const cls = (typeof cur.className === 'string' ? cur.className : '').toLowerCase();
      const hasAriaExp = cur.hasAttribute('aria-expanded') || cur.hasAttribute('aria-haspopup');
      const hasToggleAttr = cur.hasAttribute('data-toggle') || cur.hasAttribute('data-dropdown') || cur.hasAttribute('data-bs-toggle');
      if (hasAriaExp || hasToggleAttr || tag === 'details' || tag === 'summary' || /\b(dropdown|accordion|collapse)\b|dropdown-|accordion-|collapse-/.test(cls)) {
        hasExpandHint = true;
      }
      if (
        tag === 'button' || tag === 'summary' || cur.getAttribute('role') === 'button' ||
        hasAriaExp || hasToggleAttr || cur.hasAttribute('onclick') ||
        (tag === 'a' && /^(#|javascript:)/i.test((cur.getAttribute('href') || '').trim()))
      ) {
        hasClickSignal = true;
      }
      if (
        (cur.hasAttribute('onmouseenter') || cur.hasAttribute('onmouseover') || /hover/.test(cls)) &&
        !cur.hasAttribute('onclick') && !hasToggleAttr && !hasAriaExp && tag !== 'summary'
      ) {
        hasHoverOnlySignal = true;
      }
      cur = cur.parentElement;
      depth += 1;
    }
    if (hasExpandHint && (!hasHoverOnlySignal || hasClickSignal)) {
      return 'click';
    }
    return '';
  };

  const findRevealTriggerHint = (el) => {
    // 若在折叠的 <details> 内，可见 <summary> 即为其确定性点击触发器
    const detailsEl = el.closest ? el.closest('details') : null;
    if (detailsEl && !detailsEl.open && isElVisible(detailsEl)) {
      const sumEl = detailsEl.querySelector(':scope > summary');
      if (sumEl && sumEl !== el && isElVisible(sumEl)) {
        const sText = normText(sumEl);
        const sSpec = buildSuggestedLocator(
          sumEl, 'summary', sumEl.id || '', sumEl.getAttribute('data-testid') || '',
          sumEl.getAttribute('name') || '', '', sumEl.getAttribute('aria-label') || '', sText
        );
        return { text: sText || '展开详情', suggested_locator: sSpec.loc, event: 'hover_or_click' };
      }
    }

    // 沿祖先链收集隐藏容器（display: none / visibility: hidden / hidden 属性），优先从最外层可见父级的直接隐藏子容器查触发器
    const hiddenChain = [];
    let cur = el.parentElement;
    while (cur && cur !== document.body && cur !== document.documentElement) {
      const st = window.getComputedStyle(cur);
      if (st.display === 'none' || st.visibility === 'hidden' || cur.hasAttribute('hidden')) {
        hiddenChain.push(cur);
      }
      cur = cur.parentElement;
    }

    const pickVisibleTrigger = (cand, requireExplicitControl = false) => {
      if (!cand || cand === el || !isElVisible(cand)) return null;
      const tTag = (cand.tagName || '').toLowerCase();
      const hasExplicitCtrl = cand.hasAttribute('aria-expanded') || cand.hasAttribute('aria-haspopup') ||
        cand.hasAttribute('data-toggle') || cand.hasAttribute('data-dropdown') || cand.hasAttribute('data-bs-toggle') ||
        cand.hasAttribute('aria-controls');
      if (requireExplicitControl) {
        if (hasExplicitCtrl) return cand;
        const innerCtrl = cand.querySelector('[aria-expanded], [aria-haspopup], [data-toggle], [data-dropdown], [data-bs-toggle], [aria-controls]');
        return (innerCtrl && innerCtrl !== el && isElVisible(innerCtrl)) ? innerCtrl : null;
      }
      if (['a', 'button', 'summary', 'label'].includes(tTag) || hasExplicitCtrl || cand.getAttribute('role') === 'button') {
        return cand;
      }
      const inner = cand.querySelector('a, button, summary, [aria-expanded], [aria-haspopup], [data-toggle], [data-dropdown], [role="button"], label');
      if (inner && inner !== el && isElVisible(inner)) return inner;
      return null;
    };

    // 从最近隐藏容器向上逐层核查，找到第一个带可见触发器的边界即返回
    for (const hContainer of hiddenChain) {
      let trigger = null;
      const parent = hContainer.parentElement;
      const isTopLevelParent = !parent || parent === document.body || parent === document.documentElement ||
        ['main', 'section'].includes((parent.tagName || '').toLowerCase());

      // 1) 同级前驱兄弟节点（若父级为 body/main/section 顶层布局容器，仅认可显式控制属性触发器，避免跨板块误关联）
      let sib = hContainer.previousElementSibling;
      let steps = 0;
      while (sib && steps < 3) {
        trigger = pickVisibleTrigger(sib, isTopLevelParent);
        if (trigger) break;
        sib = sib.previousElementSibling;
        steps += 1;
      }
      // 2) 直接父节点（非顶层布局容器）下排在隐藏容器前的可见触发器，或父节点本身
      if (!trigger && parent && !isTopLevelParent) {
        for (const child of Array.from(parent.children)) {
          if (child === hContainer) break;
          trigger = pickVisibleTrigger(child, false);
          if (trigger) break;
        }
        if (!trigger && isElVisible(parent)) {
          trigger = pickVisibleTrigger(parent, false);
        }
      }
      if (trigger) {
        const tTag = (trigger.tagName || '').toLowerCase();
        const tText = normText(trigger) || (trigger.getAttribute('aria-label') || '').trim();
        const tSpec = buildSuggestedLocator(
          trigger,
          tTag,
          trigger.id || '',
          trigger.getAttribute('data-testid') || '',
          trigger.getAttribute('name') || '',
          trigger.getAttribute('placeholder') || '',
          trigger.getAttribute('aria-label') || '',
          tText
        );
        return {
          text: tText,
          suggested_locator: tSpec.loc,
          event: 'hover_or_click',
        };
      }
    }
    return null;
  };

  const semanticNodes = Array.from(document.querySelectorAll(semanticSelector));
  const semanticSet = new Set(semanticNodes);

  // 通用可点击非表单控件启发式补充（上限 40 个）
  const heuristicNodes = [];
  const candidateContainers = Array.from(document.querySelectorAll('li, span, tr, div, label'));
  const interactiveAncestorSel = 'details, [role="menu"], [role="listbox"], [role="dialog"], [role="table"]';
  for (const el of candidateContainers) {
    if (heuristicNodes.length >= 40) break;
    if (semanticSet.has(el)) continue;
    const tag = (el.tagName || '').toLowerCase();
    const style = window.getComputedStyle(el);
    const rect = el.getBoundingClientRect ? el.getBoundingClientRect() : { width: 0, height: 0 };
    if (rect.width > window.innerWidth * 0.9 && rect.height > window.innerHeight * 0.6) continue;

    const rawText = normText(el);
    const hasShortText = rawText.length >= 1 && rawText.length <= 60;
    const hasIdentityAttr = Boolean(
      el.id || el.getAttribute('data-testid') || el.getAttribute('name') ||
      el.getAttribute('aria-label') || el.getAttribute('role') ||
      el.getAttribute('data-value') || el.getAttribute('data-url') || el.getAttribute('data-action')
    );
    if (!hasShortText && !hasIdentityAttr) continue;

    const byCursor = style.cursor === 'pointer';
    const byAttr = el.hasAttribute('onclick') || typeof el.onclick === 'function' || el.hasAttribute('role') || hasInteractiveDataAttr(el);
    const inInteractiveGroup = Boolean(el.closest && el.closest(interactiveAncestorSel)) && (byCursor || byAttr || tag === 'li' || tag === 'tr' || tag === 'label');

    if (byCursor || byAttr || inInteractiveGroup) {
      heuristicNodes.push(el);
    }
  }

  const allNodes = semanticNodes.concat(heuristicNodes);
  const visibleElements = [];
  const hiddenElements = [];
  const seen = new Set();

  for (const el of allNodes) {
    const isVisible = isElVisible(el);
    const tag = (el.tagName || '').toLowerCase();
    const id = el.id || '';
    const testid = el.getAttribute('data-testid') || '';
    const name = el.getAttribute('name') || '';
    const type = el.getAttribute('type') || '';
    const placeholder = el.getAttribute('placeholder') || '';
    const ariaLabel = el.getAttribute('aria-label') || '';
    const role = el.getAttribute('role') || '';
    const rawHref = (el.getAttribute('href') || '').trim();
    const href = rawHref && !rawHref.startsWith('javascript:') ? rawHref.slice(-80) : '';
    let target = (el.getAttribute('target') || '').trim();
    if (!target && el.closest) {
      const parentA = el.closest('a[target]');
      if (parentA) target = (parentA.getAttribute('target') || '').trim();
    }
    const rawText = normText(el);
    if (type === 'hidden') continue;

    let revealHint = null;
    if (!isVisible) {
      if (hiddenElements.length >= 35) continue;
      revealHint = findRevealTriggerHint(el);
      const isKeyHidden = Boolean(
        href || name || testid || id || revealHint ||
        el.getAttribute('data-action') || el.getAttribute('data-url') || el.getAttribute('data-value')
      );
      if (!isKeyHidden) continue;
    }

    const spec = buildSuggestedLocator(el, tag, id, testid, name, placeholder, ariaLabel, rawText);
    const sig = `${tag}|${testid}|${id}|${name}|${placeholder}|${rawText}|${href}|${isVisible}|${spec.loc}`;
    if (seen.has(sig)) continue;
    seen.add(sig);

    const dupInfo = countDuplicates(el, spec);
    const expandBy = detectExpandBy(el);

    let locatorHint = '';
    if (dupInfo.dupTotal > 1 && (dupInfo.firstIsHidden || dupInfo.hasHiddenAhead)) {
      if (spec.kind === 'css') {
        locatorHint = `匹配 ${dupInfo.dupTotal} 个节点且前方存在隐藏副本，建议追加 :visible（如 ${spec.css}:visible）`;
      } else {
        locatorHint = `匹配 ${dupInfo.dupTotal} 个节点且前方存在隐藏副本，建议使用 visible_first(...) 或限定可见父容器`;
      }
    }

    const item = {
      tag,
      id,
      testid,
      name,
      type,
      placeholder,
      aria_label: ariaLabel,
      role,
      text: rawText,
      href,
      target,
      visible: isVisible,
      in_iframe: false,
      suggested_locator: spec.loc,
      dup_total: dupInfo.dupTotal,
      dup_visible_index: dupInfo.dupVisibleIndex,
      visible_count: dupInfo.visibleCount,
      has_hidden_ahead: dupInfo.hasHiddenAhead,
      multi_match_has_hidden: dupInfo.multiMatchHasHidden,
    };
    if (locatorHint) item.locator_hint = locatorHint;
    if (expandBy) item.expand_by = expandBy;
    if (revealHint) item.reveal_trigger_hint = revealHint;

    if (isVisible) {
      if (visibleElements.length < 140) visibleElements.push(item);
    } else {
      hiddenElements.push(item);
    }
    if (visibleElements.length >= 140 && hiddenElements.length >= 35) break;
  }

  return {
    title: document.title || '',
    url: window.location.href,
    raw_html_bytes: rawHtmlLen,
    elements: visibleElements.concat(hiddenElements),
  };
}
"""


def _normalize_url_path(url: str) -> str:
    """归一化 URL path（处理根路径空串与尾斜杠差异，用于精确判定路径级重定向）。"""
    try:
        path = (urlparse((url or "").strip()).path or "/").strip()
    except Exception:
        path = "/"
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/")
    return path or "/"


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
                cur_url = (snap.get("url") or page.url or url).strip()
                cur_title = snap.get("title", "")
                req_path = _normalize_url_path(url)
                final_path = _normalize_url_path(cur_url)
                is_redirected = req_path != final_path
                redirect_target = cur_url if is_redirected else ""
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
                    el["requested_url"] = url
                    el["final_url"] = cur_url
                    el["redirected"] = is_redirected
                    el["redirect_target"] = redirect_target
                all_elements.extend(page_els)

                # 通用同源 iframe 交互控件扫描（解决弹窗 iframe 表单在生成期不可见痛点）
                if not page_blocked:
                    iframe_collected = 0
                    for fr in page.frames:
                        if fr == page.main_frame or iframe_collected >= 35:
                            continue
                        fr_url = (fr.url or "").strip()
                        if not fr_url or fr_url.startswith("about:") or fr_url.startswith("javascript:"):
                            continue
                        try:
                            fr_snap = fr.evaluate(_DOM_EXTRACT_JS)
                            for fel in (fr_snap.get("elements") or [])[: (35 - iframe_collected)]:
                                fel["in_iframe"] = True
                                fel["frame_url"] = fr_url[-80:]
                                fel["view_name"] = f"iframe:{fr_url[-40:]}"
                                fel["requested_url"] = url
                                fel["final_url"] = cur_url
                                fel["redirected"] = is_redirected
                                fel["redirect_target"] = redirect_target
                                all_elements.append(fel)
                                iframe_collected += 1
                        except Exception:
                            pass

                pages_summary.append(
                    {
                        "url": cur_url,
                        "requested_url": url,
                        "final_url": cur_url,
                        "redirected": is_redirected,
                        "redirect_target": redirect_target,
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
                                    el["requested_url"] = url
                                    el["final_url"] = cur_url
                                    el["redirected"] = is_redirected
                                    el["redirect_target"] = redirect_target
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
        key = (
            el.get("requested_url"),
            el.get("testid"),
            el.get("id"),
            el.get("name"),
            el.get("tag"),
            el.get("text"),
            el.get("placeholder"),
            el.get("href"),
            bool(el.get("visible", True)),
            bool(el.get("in_iframe")),
        )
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
