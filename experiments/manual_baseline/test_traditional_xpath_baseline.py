"""论文第五章传统基线对比脚本：模拟传统硬编码脆弱定位器（无 AI 自愈，前端改版至 V2 即崩溃）。"""

import os
import pytest
from playwright.sync_api import sync_playwright, expect

BASE_URL = os.environ.get("MALL_URL", "http://127.0.0.1:8000/mall")


def test_traditional_fragile_mall_checkout():
    """传统硬编码脚本：依赖 V1 固定 DOM 路径与按钮文案，未具备定位自愈能力。"""
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 1280, "height": 720})
        page = context.new_page()
        page.set_default_timeout(4000)
        try:
            page.goto(BASE_URL, wait_until="domcontentloaded")
            # 模拟传统脚本直接硬编码固定 ID 与精确按钮路径
            page.locator('xpath=//header//button[@data-testid="nav-login-btn"]').click()
            page.locator('xpath=//input[@data-testid="login-username"]').fill("buyer01")
            page.locator('xpath=//input[@data-testid="login-password"]').fill("123456")
            page.locator('xpath=//button[@data-testid="login-submit-btn"]').click()
            expect(page.locator('[data-testid="current-user-badge"]')).to_contain_text("buyer01")

            page.locator('xpath=//input[@id="search-input"]').fill("耳机")
            page.locator('xpath=//button[@id="search-btn"]').click()
            page.locator('xpath=//button[@data-testid="add-cart-1"]').click()
            page.locator('xpath=//button[@data-testid="nav-cart-btn"]').click()
            page.locator('xpath=//input[@data-testid="coupon-input"]').fill("SAVE30")
            page.locator('xpath=//button[@data-testid="apply-coupon-btn"]').click()
            expect(page.locator('[data-testid="cart-payable-amount"]')).to_contain_text("269.00")
            page.locator('xpath=//button[@data-testid="checkout-submit-btn"]').click()
            expect(page.locator('[data-testid="toast-banner"]')).to_contain_text("下单成功")
        finally:
            context.close()
            browser.close()
