/* 星云演示商城前端逻辑（与测试平台会话完全隔离，使用 nebula_mall_* 前缀键） */

const MALL_USER_KEY = "nebula_mall_user";
let sandboxConfig = {
  ui_version: "v1",
  bug_coupon_no_discount: false,
  bug_empty_password_login: false,
  bug_negative_cart_qty: false,
};
let currentCategory = "全部";
let currentKeyword = "";
let currentCart = { items: [], total_count: 0, subtotal: 0, discount: 0, payable: 0, coupon_code: "", coupon_msg: "" };
let authMode = "login";

function getMallUser() {
  return localStorage.getItem(MALL_USER_KEY) || "";
}

function setMallUser(username) {
  if (username) {
    localStorage.setItem(MALL_USER_KEY, username);
  } else {
    localStorage.removeItem(MALL_USER_KEY);
  }
}

async function mallApi(path, options = {}) {
  const res = await fetch(`/api/mall${path}`, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  const body = await res.json();
  if (body.code !== 0) {
    throw new Error(body.message || "商城接口请求失败");
  }
  return body.data;
}

function showToast(msg, isError = false) {
  const el = document.getElementById("toast-banner");
  el.textContent = msg;
  el.classList.remove("hidden", "error");
  if (isError) el.classList.add("error");
  clearTimeout(window.__mallToastTimer);
  window.__mallToastTimer = setTimeout(() => el.classList.add("hidden"), 5000);
}

function openModal(id) {
  document.getElementById(id).classList.remove("hidden");
}

function closeModal(id) {
  document.getElementById(id).classList.add("hidden");
}

async function initMall() {
  try {
    sandboxConfig = await mallApi("/sandbox/config");
    renderSandboxBar();
    renderHeaderControls();
    await loadProducts();
    await refreshCartBadge();
  } catch (e) {
    showToast("初始化演示商城失败：" + e.message, true);
  }
}

function renderSandboxBar() {
  const isV2 = sandboxConfig.ui_version === "v2";
  document.getElementById("version-indicator").textContent = isV2 ? "当前版本：V2 改版（定位已变更）" : "当前版本：V1 标准版";
  document.getElementById("toggle-version-btn").textContent = isV2 ? "切回 V1 标准版" : "切换至 V2 改版（演示AI自愈）";
  document.getElementById("chk-bug-coupon").checked = !!sandboxConfig.bug_coupon_no_discount;
  document.getElementById("chk-bug-login").checked = !!sandboxConfig.bug_empty_password_login;
  document.getElementById("chk-bug-cart").checked = !!sandboxConfig.bug_negative_cart_qty;
}

function renderHeaderControls() {
  const isV2 = sandboxConfig.ui_version === "v2";
  const user = getMallUser();
  const searchWrap = document.getElementById("search-container");
  if (!isV2) {
    searchWrap.innerHTML = `
      <input id="search-input" data-testid="search-input" value="${currentKeyword}" placeholder="搜索商品名称，如 耳机 / 键盘 / 显示器" />
      <button id="search-btn" data-testid="search-btn" class="btn btn-primary" onclick="doSearch()">搜索</button>
    `;
  } else {
    searchWrap.innerHTML = `
      <div class="v2-search-box" style="display:flex;flex:1;gap:8px;">
        <input id="v2-query-box" data-testid="v2-search-field" aria-label="商品检索关键词" value="${currentKeyword}" placeholder="搜好物：耳机 / 机械键盘..." />
        <button id="v2-do-search" data-testid="v2-do-search" class="btn btn-primary" onclick="doSearch()">搜好物</button>
      </div>
    `;
  }

  const navWrap = document.getElementById("nav-actions-container");
  const cartTestId = isV2 ? "v2-bag-trigger" : "nav-cart-btn";
  const cartText = isV2 ? "购物袋" : "购物车";
  const loginTestId = isV2 ? "v2-signin-entry" : "nav-login-btn";

  navWrap.innerHTML = `
    <button data-testid="${cartTestId}" class="btn" onclick="openCartModal()">
      ${cartText} <span data-testid="cart-count-badge" class="badge-count">${currentCart.total_count || 0}</span>
    </button>
    <button data-testid="nav-orders-btn" class="btn" onclick="openOrdersModal()">我的订单</button>
    <button data-testid="nav-address-btn" class="btn" onclick="openAddressModal()">收货地址</button>
    ${
      user
        ? `<span data-testid="current-user-badge" class="user-chip">已登录：${user}</span>
           <button data-testid="nav-logout-btn" class="btn btn-sm" onclick="logoutMall()">退出</button>`
        : `<button data-testid="${loginTestId}" class="btn btn-primary" onclick="openAuthModal('login')">登录 / 注册</button>`
    }
  `;
}

async function toggleUiVersion() {
  const next = sandboxConfig.ui_version === "v1" ? "v2" : "v1";
  sandboxConfig = await mallApi("/sandbox/config", {
    method: "POST",
    body: JSON.stringify({ ui_version: next }),
  });
  renderSandboxBar();
  renderHeaderControls();
  await loadProducts();
  showToast(`已切换演示商城至 ${next.toUpperCase()} 版本`);
}

async function syncBugs() {
  sandboxConfig = await mallApi("/sandbox/config", {
    method: "POST",
    body: JSON.stringify({
      bug_coupon_no_discount: document.getElementById("chk-bug-coupon").checked,
      bug_empty_password_login: document.getElementById("chk-bug-login").checked,
      bug_negative_cart_qty: document.getElementById("chk-bug-cart").checked,
    }),
  });
  showToast("演示商城缺陷注入开关已同步更新");
}

async function resetSandboxData() {
  await mallApi("/sandbox/reset", {
    method: "POST",
    body: JSON.stringify({ keep_config: true }),
  });
  setMallUser("");
  currentKeyword = "";
  currentCategory = "全部";
  await initMall();
  showToast("演示商城沙盒业务数据已一键重置");
}

async function doSearch() {
  const inp = document.getElementById("search-input") || document.getElementById("v2-query-box");
  currentKeyword = inp ? inp.value.trim() : "";
  await loadProducts();
}

function resetSearch() {
  currentKeyword = "";
  currentCategory = "全部";
  renderHeaderControls();
  loadProducts();
}

function filterCategory(cat, btnEl) {
  currentCategory = cat;
  document.querySelectorAll(".cat-btn").forEach((b) => b.classList.remove("active"));
  if (btnEl) btnEl.classList.add("active");
  loadProducts();
}

async function loadProducts() {
  const params = new URLSearchParams();
  if (currentKeyword) params.set("keyword", currentKeyword);
  if (currentCategory && currentCategory !== "全部") params.set("category", currentCategory);
  const products = await mallApi(`/products?${params.toString()}`);
  const grid = document.getElementById("product-grid");
  const isV2 = sandboxConfig.ui_version === "v2";

  if (!products.length) {
    grid.innerHTML = `<div style="grid-column:1/-1;text-align:center;padding:48px;color:#64748b;">未检索到匹配商品，请更换关键词</div>`;
    return;
  }

  grid.innerHTML = products
    .map((p) => {
      const addTestId = isV2 ? `v2-quick-buy-${p.id}` : `add-cart-${p.id}`;
      const addLabel = isV2 ? "立即加购" : "加入购物车";
      const detailTestId = isV2 ? `v2-item-view-${p.id}` : `detail-btn-${p.id}`;
      return `
        <article class="product-card" data-product-id="${p.id}">
          <div>
            <span class="product-tag">${p.category} · ${p.tag}</span>
            <h4 class="product-title">${p.name}</h4>
            <p class="product-desc">${p.summary}</p>
          </div>
          <div>
            <div class="row-between">
              <span class="product-price">¥${Number(p.price).toFixed(2)}</span>
              <small style="color:#64748b;">库存 ${p.stock} · 评价 ${p.reviews.length}</small>
            </div>
            <div class="product-actions">
              <button data-testid="${detailTestId}" class="btn" onclick="openDetailModal(${p.id})">查看详情</button>
              <button data-testid="${addTestId}" class="btn btn-primary" onclick="addToCart(${p.id})">${addLabel}</button>
            </div>
          </div>
        </article>
      `;
    })
    .join("");
}

// ---------- 登录与注册 ----------
function openAuthModal(mode = "login") {
  authMode = mode;
  switchAuthMode(mode);
  openModal("auth-modal");
}

function switchAuthMode(mode) {
  authMode = mode;
  document.getElementById("tab-login").classList.toggle("active", mode === "login");
  document.getElementById("tab-register").classList.toggle("active", mode === "register");
  document.getElementById("auth-modal-title").textContent = mode === "login" ? "账号登录" : "注册新账号";
  const isV2 = sandboxConfig.ui_version === "v2";
  const box = document.getElementById("auth-form-container");

  if (mode === "login") {
    const userTid = isV2 ? "v2-account-input" : "login-username";
    const passTid = isV2 ? "v2-secret-input" : "login-password";
    const btnTid = isV2 ? "v2-signin-go" : "login-submit-btn";
    const btnText = isV2 ? "确认登录商城" : "立即登录";
    box.innerHTML = `
      <div class="form-group">
        <label>用户名（演示账号：buyer01）</label>
        <input id="mall-login-user" data-testid="${userTid}" placeholder="请输入用户名" />
      </div>
      <div class="form-group">
        <label>密码（演示密码：123456）</label>
        <input id="mall-login-pass" type="password" data-testid="${passTid}" placeholder="请输入密码" />
      </div>
      <button data-testid="${btnTid}" class="btn btn-primary" style="width:100%;" onclick="submitLogin()">${btnText}</button>
    `;
  } else {
    box.innerHTML = `
      <div class="form-group">
        <label>新用户名（至少3位）</label>
        <input id="mall-reg-user" data-testid="reg-username" placeholder="如 newbuyer99" />
      </div>
      <div class="form-group">
        <label>登录密码（至少6位）</label>
        <input id="mall-reg-pass" type="password" data-testid="reg-password" placeholder="请输入至少6位密码" />
      </div>
      <div class="form-group">
        <label>手机号</label>
        <input id="mall-reg-phone" data-testid="reg-phone" placeholder="13800138001" />
      </div>
      <button data-testid="reg-submit-btn" class="btn btn-primary" style="width:100%;" onclick="submitRegister()">完成注册并登录</button>
    `;
  }
}

async function submitLogin() {
  const username = document.getElementById("mall-login-user").value;
  const password = document.getElementById("mall-login-pass").value;
  try {
    const data = await mallApi("/auth/login", {
      method: "POST",
      body: JSON.stringify({ username, password }),
    });
    setMallUser(data.username);
    closeModal("auth-modal");
    renderHeaderControls();
    await refreshCartBadge();
    showToast(`欢迎回来，${data.username}！`);
  } catch (e) {
    showToast("登录失败：" + e.message, true);
  }
}

async function submitRegister() {
  const username = document.getElementById("mall-reg-user").value;
  const password = document.getElementById("mall-reg-pass").value;
  const phone = document.getElementById("mall-reg-phone").value;
  try {
    const data = await mallApi("/auth/register", {
      method: "POST",
      body: JSON.stringify({ username, password, phone }),
    });
    setMallUser(data.username);
    closeModal("auth-modal");
    renderHeaderControls();
    await refreshCartBadge();
    showToast(`注册成功并已登录：${data.username}`);
  } catch (e) {
    showToast("注册失败：" + e.message, true);
  }
}

function logoutMall() {
  setMallUser("");
  renderHeaderControls();
  refreshCartBadge();
  showToast("已退出商城账号");
}

// ---------- 商品详情与评论 ----------
async function openDetailModal(productId) {
  const p = await mallApi(`/products/${productId}`);
  document.getElementById("detail-modal-title").textContent = `${p.name} — ¥${Number(p.price).toFixed(2)}`;
  const body = document.getElementById("detail-modal-body");
  body.innerHTML = `
    <p style="margin-top:0;color:#475569;">${p.summary}</p>
    <div style="margin-bottom:16px;">
      <button data-testid="detail-add-cart-btn" class="btn btn-primary" onclick="addToCart(${p.id})">立即加入购物车</button>
    </div>
    <hr style="border:none;border-top:1px solid #e2e8f0;margin:14px 0;" />
    <h4>商品评价（${p.reviews.length}）</h4>
    <div class="form-group">
      <textarea id="new-review-content" data-testid="review-input" rows="2" placeholder="写下你对商品的真实体验..."></textarea>
    </div>
    <button data-testid="review-submit-btn" class="btn btn-primary btn-sm" onclick="submitReview(${p.id})">发表评价</button>
    <div data-testid="detail-review-list" style="margin-top:14px;">
      ${
        p.reviews.length
          ? p.reviews
              .map(
                (r) => `
                <div class="review-card">
                  <div class="row-between"><strong>${r.username}</strong><small>${r.created_at}</small></div>
                  <p style="margin:6px 0 0;">${r.content}</p>
                </div>`
              )
              .join("")
          : `<p style="color:#94a3b8;">暂无买家评论，欢迎抢占沙发！</p>`
      }
    </div>
  `;
  openModal("detail-modal");
}

async function submitReview(productId) {
  const content = document.getElementById("new-review-content").value;
  try {
    await mallApi(`/products/${productId}/reviews`, {
      method: "POST",
      body: JSON.stringify({ username: getMallUser() || "buyer01", rating: 5, content }),
    });
    showToast("评价发表成功");
    await openDetailModal(productId);
    await loadProducts();
  } catch (e) {
    showToast("发表评价失败：" + e.message, true);
  }
}

// ---------- 购物车、优惠券与结算 ----------
async function refreshCartBadge() {
  const user = getMallUser() || "buyer01";
  currentCart = await mallApi(`/cart?username=${encodeURIComponent(user)}`);
  const badge = document.querySelector('[data-testid="cart-count-badge"]');
  if (badge) badge.textContent = currentCart.total_count || 0;
}

async function addToCart(productId) {
  const user = getMallUser() || "buyer01";
  try {
    currentCart = await mallApi("/cart/add", {
      method: "POST",
      body: JSON.stringify({ username: user, product_id: productId, quantity: 1 }),
    });
    renderHeaderControls();
    showToast("商品已加入购物车");
  } catch (e) {
    showToast(e.message, true);
  }
}

async function openCartModal() {
  await refreshCartBadge();
  renderCartModal();
  openModal("cart-modal");
}

function renderCartModal() {
  const isV2 = sandboxConfig.ui_version === "v2";
  const couponBtnTid = isV2 ? "v2-coupon-verify-btn" : "apply-coupon-btn";
  const checkoutTid = isV2 ? "v2-confirm-order-btn" : "checkout-submit-btn";
  const body = document.getElementById("cart-modal-body");

  if (!currentCart.items.length) {
    body.innerHTML = `<p style="text-align:center;color:#64748b;padding:24px 0;">购物车空空如也，快去挑选商品吧！</p>`;
    return;
  }

  body.innerHTML = `
    ${currentCart.items
      .map(
        (it) => `
        <div class="cart-row row-between">
          <div>
            <strong>${it.name}</strong>
            <div style="font-size:13px;color:#64748b;">单价 ¥${it.price.toFixed(2)} · 小计 ¥${it.line_total.toFixed(2)}</div>
          </div>
          <div style="display:flex;align-items:center;gap:6px;">
            <input type="number" data-testid="cart-qty-${it.product_id}" value="${it.quantity}" style="width:72px;padding:5px 8px;border:1px solid #cbd5e1;border-radius:6px;"
              onchange="updateCartItemQty(${it.product_id}, this.value)" />
            <button class="btn btn-sm btn-danger" onclick="updateCartItemQty(${it.product_id}, 0)">移除</button>
          </div>
        </div>`
      )
      .join("")}
    <div style="display:flex;gap:8px;margin-top:12px;">
      <input id="mall-coupon-input" data-testid="coupon-input" value="${currentCart.coupon_code || ""}" placeholder="输入优惠码，如 SAVE30" style="flex:1;padding:8px 12px;border:1px solid #cbd5e1;border-radius:8px;" />
      <button data-testid="${couponBtnTid}" class="btn btn-primary" onclick="applyCouponCode()">${isV2 ? "核销优惠码" : "应用优惠券"}</button>
    </div>
    ${currentCart.coupon_msg ? `<p data-testid="coupon-status-msg" style="font-size:13px;color:#1d4ed8;margin:8px 0 0;">${currentCart.coupon_msg}</p>` : ""}
    <div class="summary-box">
      <div class="row-between"><span>商品小计：</span><strong>¥${currentCart.subtotal.toFixed(2)}</strong></div>
      <div class="row-between" style="margin-top:4px;"><span>优惠减免：</span><strong style="color:#059669;">-¥${currentCart.discount.toFixed(2)}</strong></div>
      <div class="row-between" style="margin-top:8px;">
        <span>实付总额：</span>
        <span data-testid="cart-payable-amount" class="payable-highlight">¥${currentCart.payable.toFixed(2)}</span>
      </div>
      <button data-testid="${checkoutTid}" class="btn btn-primary" style="width:100%;margin-top:14px;" onclick="submitCheckout()">${isV2 ? "立即提交订单" : "去结算下单"}</button>
    </div>
  `;
}

async function updateCartItemQty(productId, rawVal) {
  const user = getMallUser() || "buyer01";
  try {
    currentCart = await mallApi("/cart/update", {
      method: "POST",
      body: JSON.stringify({ username: user, product_id: productId, quantity: parseInt(rawVal, 10) }),
    });
    renderHeaderControls();
    renderCartModal();
  } catch (e) {
    showToast("修改数量失败：" + e.message, true);
    renderCartModal();
  }
}

async function applyCouponCode() {
  const user = getMallUser() || "buyer01";
  const code = document.getElementById("mall-coupon-input").value;
  try {
    currentCart = await mallApi("/cart/coupon", {
      method: "POST",
      body: JSON.stringify({ username: user, coupon_code: code }),
    });
    renderCartModal();
    showToast(currentCart.coupon_msg || "优惠券已更新");
  } catch (e) {
    showToast(e.message, true);
  }
}

async function submitCheckout() {
  const user = getMallUser() || "buyer01";
  try {
    const order = await mallApi("/checkout", {
      method: "POST",
      body: JSON.stringify({ username: user }),
    });
    await refreshCartBadge();
    renderHeaderControls();
    closeModal("cart-modal");
    showToast(`下单成功！订单号：${order.order_no}，实付 ¥${order.payable.toFixed(2)}`);
  } catch (e) {
    showToast("结算失败：" + e.message, true);
  }
}

// ---------- 订单、模拟支付与物流 ----------
async function openOrdersModal() {
  const user = getMallUser() || "buyer01";
  const orders = await mallApi(`/orders?username=${encodeURIComponent(user)}`);
  const statusMap = { unpaid: "待支付", paid: "已支付", shipped: "已发货/运输中", completed: "已完成" };
  const body = document.getElementById("orders-modal-body");

  if (!orders.length) {
    body.innerHTML = `<p style="text-align:center;color:#64748b;">暂无历史订单</p>`;
  } else {
    body.innerHTML = orders
      .map(
        (o) => `
        <div class="order-card" data-testid="order-card-${o.order_no}">
          <div class="row-between">
            <strong>订单号：${o.order_no}</strong>
            <span class="product-tag">${statusMap[o.status] || o.status}</span>
          </div>
          <div style="font-size:13px;color:#475569;margin:6px 0;">
            商品：${o.items.map((i) => `${i.name} × ${i.quantity}`).join("、")} ｜ 实付：<strong>¥${o.payable.toFixed(2)}</strong>
          </div>
          <div style="font-size:12px;color:#64748b;">收货地址：${o.address_text}</div>
          <ul class="logistics-list">
            ${o.logistics.map((l) => `<li>[${l.time}] ${l.desc}</li>`).join("")}
          </ul>
          <div style="margin-top:10px;display:flex;gap:8px;">
            ${o.status === "unpaid" ? `<button data-testid="pay-order-btn" class="btn btn-sm btn-primary" onclick="payOrder('${o.order_no}')">模拟立即支付</button>` : ""}
            ${o.status === "shipped" ? `<button data-testid="confirm-receive-btn" class="btn btn-sm btn-success" onclick="confirmOrder('${o.order_no}')">确认收货</button>` : ""}
          </div>
        </div>`
      )
      .join("");
  }
  openModal("orders-modal");
}

async function payOrder(orderNo) {
  const user = getMallUser() || "buyer01";
  try {
    await mallApi("/orders/pay", { method: "POST", body: JSON.stringify({ username: user, order_no: orderNo }) });
    showToast(`订单 ${orderNo} 模拟支付成功并已发货`);
    await openOrdersModal();
  } catch (e) {
    showToast(e.message, true);
  }
}

async function confirmOrder(orderNo) {
  const user = getMallUser() || "buyer01";
  try {
    await mallApi("/orders/confirm", { method: "POST", body: JSON.stringify({ username: user, order_no: orderNo }) });
    showToast(`订单 ${orderNo} 已确认收货`);
    await openOrdersModal();
  } catch (e) {
    showToast(e.message, true);
  }
}

// ---------- 收货地址管理 ----------
async function openAddressModal() {
  const user = getMallUser() || "buyer01";
  const addrs = await mallApi(`/addresses?username=${encodeURIComponent(user)}`);
  const body = document.getElementById("address-modal-body");
  body.innerHTML = `
    <div style="margin-bottom:14px;">
      ${
        addrs.length
          ? addrs
              .map(
                (a) => `
                <div class="addr-card row-between">
                  <div>
                    <strong>${a.receiver} ${a.phone}</strong> ${a.is_default ? '<span class="product-tag">默认</span>' : ""}
                    <div style="font-size:13px;color:#475569;">${a.region} ${a.detail}</div>
                  </div>
                  <button class="btn btn-sm btn-danger" onclick="removeAddress(${a.id})">删除</button>
                </div>`
              )
              .join("")
          : `<p style="color:#64748b;">暂无收货地址</p>`
      }
    </div>
    <h4>新增收货地址</h4>
    <div class="form-group"><input id="addr-receiver" data-testid="addr-receiver" placeholder="收货人姓名" /></div>
    <div class="form-group"><input id="addr-phone" data-testid="addr-phone" placeholder="手机号" /></div>
    <div class="form-group"><input id="addr-region" data-testid="addr-region" value="四川省成都市双流区" placeholder="省市区" /></div>
    <div class="form-group"><input id="addr-detail" data-testid="addr-detail" placeholder="详细街道门牌号" /></div>
    <button data-testid="addr-submit-btn" class="btn btn-primary" onclick="saveNewAddress()">保存收货地址</button>
  `;
  openModal("address-modal");
}

async function saveNewAddress() {
  const user = getMallUser() || "buyer01";
  try {
    await mallApi("/addresses", {
      method: "POST",
      body: JSON.stringify({
        username: user,
        receiver: document.getElementById("addr-receiver").value,
        phone: document.getElementById("addr-phone").value,
        region: document.getElementById("addr-region").value,
        detail: document.getElementById("addr-detail").value,
        is_default: true,
      }),
    });
    showToast("收货地址保存成功");
    await openAddressModal();
  } catch (e) {
    showToast("保存地址失败：" + e.message, true);
  }
}

async function removeAddress(id) {
  const user = getMallUser() || "buyer01";
  await mallApi(`/addresses/${id}?username=${encodeURIComponent(user)}`, { method: "DELETE" });
  showToast("收货地址已删除");
  await openAddressModal();
}

window.addEventListener("DOMContentLoaded", () => {
  initMallTheme();
  initMall();
});

function initMallTheme() {
  const apply = () => {
    const mode = localStorage.getItem("autotest_theme_mode") || "system";
    const prefersDark = window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches;
    const isDark = mode === "dark" || (mode === "system" && prefersDark);
    document.documentElement.classList.toggle("dark", isDark);
    document.documentElement.style.colorScheme = isDark ? "dark" : "light";
    ["light", "dark", "system"].forEach((m) => {
      const btn = document.getElementById(`mall-theme-${m}`);
      if (btn) btn.classList.toggle("active", mode === m);
    });
  };
  apply();
  if (window.matchMedia) {
    const mq = window.matchMedia("(prefers-color-scheme: dark)");
    if (mq.addEventListener) mq.addEventListener("change", apply);
  }
}

function setMallTheme(mode) {
  localStorage.setItem("autotest_theme_mode", mode);
  initMallTheme();
}
