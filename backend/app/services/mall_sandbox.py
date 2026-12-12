"""内置星云演示商城独立沙盒服务（JSON 独立持久化，全覆盖学长表4-1全部11项商城功能）。"""

import copy
import json
import threading
from datetime import datetime, timezone, timedelta
from typing import Dict, Any, List, Optional

from ..config import MALL_SANDBOX_FILE, ensure_directories

BJ_TZ = timezone(timedelta(hours=8))
_SANDBOX_LOCK = threading.RLock()


def _now_str() -> str:
    return datetime.now(BJ_TZ).strftime("%Y-%m-%d %H:%M:%S")


def _default_sandbox_state() -> Dict[str, Any]:
    """初始干净沙盒数据集（支持随时一键恢复或执行前自动重置）。"""
    return {
        "config": {
            "ui_version": "v1",  # v1 / v2（切换关键元素定位与DOM层级以演示AI自愈）
            "bug_coupon_no_discount": False,  # 缺陷1：优惠券提示核销成功但应付金额未减价
            "bug_empty_password_login": False,  # 缺陷2：空密码可直接绕过登录校验
            "bug_negative_cart_qty": False,  # 缺陷3：购物车允许修改为负数导致金额为负
        },
        "users": {
            "buyer01": {
                "username": "buyer01",
                "password": "123456",
                "nickname": "星云测试买家",
                "phone": "13800138000",
            },
            "demo_user": {
                "username": "demo_user",
                "password": "password123",
                "nickname": "答辩演示账号",
                "phone": "13900139000",
            },
        },
        "products": [
            {
                "id": 1,
                "name": "星云 Pro 无线降噪耳机",
                "category": "音频数码",
                "price": 299.0,
                "stock": 50,
                "tag": "热销爆款",
                "summary": "主动降噪 42dB，蓝牙 5.4，36 小时超长续航，适配学习与通勤。",
                "reviews": [
                    {
                        "id": 101,
                        "username": "buyer01",
                        "rating": 5,
                        "content": "降噪效果非常出色，佩戴舒适，物流很快！",
                        "created_at": "2026-12-01 10:00:00",
                    }
                ],
            },
            {
                "id": 2,
                "name": "极客 87 键三模机械键盘",
                "category": "外设键鼠",
                "price": 359.0,
                "stock": 35,
                "tag": "程序员优选",
                "summary": "热插拔红轴、PBT 双色键帽、蓝牙/2.4G/有线三模切换。",
                "reviews": [
                    {
                        "id": 102,
                        "username": "demo_user",
                        "rating": 5,
                        "content": "敲代码手感极佳，声音清脆不吵人。",
                        "created_at": "2026-12-02 15:20:00",
                    }
                ],
            },
            {
                "id": 3,
                "name": "轻羽 27 英寸 4K 护眼显示器",
                "category": "电脑办公",
                "price": 1299.0,
                "stock": 20,
                "tag": "硬件防蓝光",
                "summary": "IPS 广色域 99% sRGB，Type-C 65W 一线反向充电。",
                "reviews": [],
            },
            {
                "id": 4,
                "name": "星云 100W 氮化镓四口快充头",
                "category": "配件好物",
                "price": 149.0,
                "stock": 80,
                "tag": "差旅必备",
                "summary": "小巧便携，笔记本手机同时满速快充。",
                "reviews": [],
            },
            {
                "id": 5,
                "name": "人体工学可调节电脑支架",
                "category": "电脑办公",
                "price": 89.0,
                "stock": 100,
                "tag": "高性价比",
                "summary": "航空铝合金材质，多角度悬停，稳固不晃动。",
                "reviews": [],
            },
        ],
        "coupons": {
            "SAVE30": {"code": "SAVE30", "min_amount": 200.0, "discount": 30.0, "title": "满200减30学习专享券"},
            "SAVE50": {"code": "SAVE50", "min_amount": 500.0, "discount": 50.0, "title": "满500减50大额补贴券"},
            "WELCOME10": {"code": "WELCOME10", "min_amount": 50.0, "discount": 10.0, "title": "新人无门槛满50减10"},
        },
        "carts": {
            "buyer01": {"items": [], "coupon_code": ""},
        },
        "addresses": {
            "buyer01": [
                {
                    "id": 1,
                    "receiver": "张同学",
                    "phone": "13800138000",
                    "region": "四川省成都市双流区",
                    "detail": "学府路软件工程实训楼 302",
                    "is_default": True,
                }
            ]
        },
        "orders": [
            {
                "order_no": "MALL-20261201-0001",
                "username": "buyer01",
                "items": [{"product_id": 4, "name": "星云 100W 氮化镓四口快充头", "price": 149.0, "quantity": 1}],
                "subtotal": 149.0,
                "discount": 10.0,
                "payable": 139.0,
                "coupon_code": "WELCOME10",
                "address_text": "张同学 13800138000 四川省成都市双流区学府路软件工程实训楼 302",
                "status": "shipped",  # unpaid / paid / shipped / completed
                "created_at": "2026-12-01 09:30:00",
                "logistics": [
                    {"time": "2026-12-01 09:35:00", "desc": "【成都市】商家已完成打包出库"},
                    {"time": "2026-12-01 18:20:00", "desc": "【成都双流转运中心】快件已发出，派送员正在派送中"},
                ],
            }
        ],
        "next_ids": {"address": 2, "order": 2, "review": 103},
    }


class MallSandboxService:
    """线程安全的演示商城独立 JSON 沙盒管理器。"""

    def __init__(self) -> None:
        ensure_directories()
        if not MALL_SANDBOX_FILE.exists():
            self.reset_state(keep_config=False)

    def _read_state(self) -> Dict[str, Any]:
        if not MALL_SANDBOX_FILE.exists():
            state = _default_sandbox_state()
            self._write_state(state)
            return state
        try:
            return json.loads(MALL_SANDBOX_FILE.read_text(encoding="utf-8"))
        except Exception:
            state = _default_sandbox_state()
            self._write_state(state)
            return state

    def _write_state(self, state: Dict[str, Any]) -> None:
        MALL_SANDBOX_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")

    def get_config(self) -> Dict[str, Any]:
        with _SANDBOX_LOCK:
            return copy.deepcopy(self._read_state()["config"])

    def update_config(
        self,
        ui_version: Optional[str] = None,
        bug_coupon_no_discount: Optional[bool] = None,
        bug_empty_password_login: Optional[bool] = None,
        bug_negative_cart_qty: Optional[bool] = None,
    ) -> Dict[str, Any]:
        with _SANDBOX_LOCK:
            state = self._read_state()
            cfg = state["config"]
            if ui_version in ("v1", "v2"):
                cfg["ui_version"] = ui_version
            if bug_coupon_no_discount is not None:
                cfg["bug_coupon_no_discount"] = bool(bug_coupon_no_discount)
            if bug_empty_password_login is not None:
                cfg["bug_empty_password_login"] = bool(bug_empty_password_login)
            if bug_negative_cart_qty is not None:
                cfg["bug_negative_cart_qty"] = bool(bug_negative_cart_qty)
            self._write_state(state)
            return copy.deepcopy(cfg)

    def reset_state(self, keep_config: bool = True) -> Dict[str, Any]:
        """重置演示商城业务数据；默认保留当前的 V1/V2 版本和缺陷注入开关以便答辩复测。"""
        with _SANDBOX_LOCK:
            old_cfg = None
            if keep_config and MALL_SANDBOX_FILE.exists():
                try:
                    old_cfg = self._read_state().get("config")
                except Exception:
                    old_cfg = None
            fresh = _default_sandbox_state()
            if keep_config and old_cfg:
                fresh["config"].update(old_cfg)
            self._write_state(fresh)
            return {"config": fresh["config"], "reset_at": _now_str()}

    # ---------- 1. 用户注册与 2. 登录 ----------
    def register_user(self, username: str, password: str, phone: str = "") -> Dict[str, Any]:
        username = (username or "").strip()
        password = (password or "").strip()
        if len(username) < 3:
            raise ValueError("用户名长度至少为 3 位")
        if len(password) < 6:
            raise ValueError("密码长度至少为 6 位")
        with _SANDBOX_LOCK:
            state = self._read_state()
            if username in state["users"]:
                raise ValueError(f"用户名 {username} 已存在，请更换其他用户名")
            state["users"][username] = {
                "username": username,
                "password": password,
                "nickname": username,
                "phone": phone or "13800000000",
            }
            state["carts"].setdefault(username, {"items": [], "coupon_code": ""})
            state["addresses"].setdefault(username, [])
            self._write_state(state)
            return {"username": username, "nickname": username, "mall_token": f"mall_sess_{username}"}

    def login_user(self, username: str, password: str) -> Dict[str, Any]:
        username = (username or "").strip()
        password = (password or "").strip()
        with _SANDBOX_LOCK:
            state = self._read_state()
            cfg = state["config"]
            user = state["users"].get(username)
            if not user:
                raise ValueError("账号不存在，请先注册或使用 buyer01")
            if not password:
                if cfg.get("bug_empty_password_login"):
                    # 缺陷开关2：故意放行空密码登录以演示 AI 缺陷断言检测
                    return {
                        "username": user["username"],
                        "nickname": user["nickname"],
                        "mall_token": f"mall_sess_{user['username']}",
                        "warning": "缺陷模式已绕过空密码校验",
                    }
                raise ValueError("密码不能为空")
            if user["password"] != password:
                raise ValueError("用户名或密码错误")
            return {
                "username": user["username"],
                "nickname": user["nickname"],
                "mall_token": f"mall_sess_{user['username']}",
            }

    # ---------- 3. 商品浏览/搜索与 11. 商品评价 ----------
    def list_products(self, keyword: str = "", category: str = "") -> List[Dict[str, Any]]:
        kw = (keyword or "").strip().lower()
        cat = (category or "").strip()
        with _SANDBOX_LOCK:
            products = self._read_state()["products"]
            result = []
            for p in products:
                if cat and cat != "全部" and p["category"] != cat:
                    continue
                if kw and kw not in p["name"].lower() and kw not in p["summary"].lower() and kw not in p["category"].lower():
                    continue
                result.append(copy.deepcopy(p))
            return result

    def get_product(self, product_id: int) -> Dict[str, Any]:
        with _SANDBOX_LOCK:
            for p in self._read_state()["products"]:
                if p["id"] == product_id:
                    return copy.deepcopy(p)
        raise ValueError("商品不存在")

    def add_review(self, product_id: int, username: str, rating: int, content: str) -> Dict[str, Any]:
        content = (content or "").strip()
        if not content:
            raise ValueError("评论内容不能为空")
        rating = max(1, min(5, int(rating)))
        with _SANDBOX_LOCK:
            state = self._read_state()
            for p in state["products"]:
                if p["id"] == product_id:
                    rid = state["next_ids"]["review"]
                    state["next_ids"]["review"] += 1
                    review = {
                        "id": rid,
                        "username": username or "匿名买家",
                        "rating": rating,
                        "content": content,
                        "created_at": _now_str(),
                    }
                    p["reviews"].insert(0, review)
                    self._write_state(state)
                    return review
        raise ValueError("商品不存在")

    # ---------- 4. 购物车与 5. 优惠券计算 ----------
    def _calc_cart(self, state: Dict[str, Any], username: str) -> Dict[str, Any]:
        cart = state["carts"].setdefault(username, {"items": [], "coupon_code": ""})
        products_map = {p["id"]: p for p in state["products"]}
        detailed_items = []
        subtotal = 0.0
        total_count = 0
        for item in cart["items"]:
            p = products_map.get(item["product_id"])
            if not p:
                continue
            qty = int(item["quantity"])
            line_total = round(p["price"] * qty, 2)
            subtotal += line_total
            total_count += qty
            detailed_items.append(
                {
                    "product_id": p["id"],
                    "name": p["name"],
                    "price": p["price"],
                    "quantity": qty,
                    "line_total": line_total,
                }
            )
        subtotal = round(subtotal, 2)
        coupon_code = (cart.get("coupon_code") or "").strip().upper()
        discount = 0.0
        coupon_msg = ""
        if coupon_code:
            cp = state["coupons"].get(coupon_code)
            if cp and subtotal >= cp["min_amount"]:
                if state["config"].get("bug_coupon_no_discount"):
                    # 缺陷开关1：提示核销成功，但故意不减扣应付金额
                    discount = 0.0
                    coupon_msg = f"已核销优惠券 {coupon_code}（{cp['title']}）"
                else:
                    discount = float(cp["discount"])
                    coupon_msg = f"已核销优惠券 {coupon_code}，立减 ¥{discount:.2f}"
            elif cp:
                coupon_msg = f"优惠券 {coupon_code} 需满 ¥{cp['min_amount']:.2f} 可用"
            else:
                coupon_msg = f"优惠券 {coupon_code} 无效"
        payable = round(max(0.0, subtotal - discount), 2) if not state["config"].get("bug_negative_cart_qty") else round(subtotal - discount, 2)
        return {
            "items": detailed_items,
            "total_count": total_count,
            "subtotal": subtotal,
            "coupon_code": coupon_code,
            "discount": discount,
            "payable": payable,
            "coupon_msg": coupon_msg,
        }

    def get_cart(self, username: str) -> Dict[str, Any]:
        with _SANDBOX_LOCK:
            state = self._read_state()
            return self._calc_cart(state, username or "guest")

    def add_to_cart(self, username: str, product_id: int, quantity: int = 1) -> Dict[str, Any]:
        user = username or "guest"
        with _SANDBOX_LOCK:
            state = self._read_state()
            if not any(p["id"] == product_id for p in state["products"]):
                raise ValueError("商品不存在")
            if quantity <= 0 and not state["config"].get("bug_negative_cart_qty"):
                raise ValueError("加入购物车数量必须大于 0")
            cart = state["carts"].setdefault(user, {"items": [], "coupon_code": ""})
            found = False
            for it in cart["items"]:
                if it["product_id"] == product_id:
                    it["quantity"] += quantity
                    found = True
                    break
            if not found:
                cart["items"].append({"product_id": product_id, "quantity": quantity})
            self._write_state(state)
            return self._calc_cart(state, user)

    def update_cart_qty(self, username: str, product_id: int, quantity: int) -> Dict[str, Any]:
        user = username or "guest"
        with _SANDBOX_LOCK:
            state = self._read_state()
            allow_neg = state["config"].get("bug_negative_cart_qty", False)
            if quantity < 0 and not allow_neg:
                raise ValueError("商品数量不能为负数")
            cart = state["carts"].setdefault(user, {"items": [], "coupon_code": ""})
            if quantity == 0:
                cart["items"] = [it for it in cart["items"] if it["product_id"] != product_id]
            else:
                for it in cart["items"]:
                    if it["product_id"] == product_id:
                        it["quantity"] = quantity
                        break
            self._write_state(state)
            return self._calc_cart(state, user)

    def apply_coupon(self, username: str, coupon_code: str) -> Dict[str, Any]:
        user = username or "guest"
        code = (coupon_code or "").strip().upper()
        with _SANDBOX_LOCK:
            state = self._read_state()
            if code and code not in state["coupons"]:
                raise ValueError(f"无效优惠码：{code}（可用测试券：SAVE30 / SAVE50 / WELCOME10）")
            cart = state["carts"].setdefault(user, {"items": [], "coupon_code": ""})
            cart["coupon_code"] = code
            self._write_state(state)
            return self._calc_cart(state, user)

    def list_coupons(self) -> List[Dict[str, Any]]:
        with _SANDBOX_LOCK:
            return list(self._read_state()["coupons"].values())

    # ---------- 8. 收货地址管理 ----------
    def list_addresses(self, username: str) -> List[Dict[str, Any]]:
        with _SANDBOX_LOCK:
            return copy.deepcopy(self._read_state()["addresses"].get(username or "guest", []))

    def add_address(self, username: str, receiver: str, phone: str, region: str, detail: str, is_default: bool = True) -> Dict[str, Any]:
        if not receiver.strip() or not phone.strip() or not detail.strip():
            raise ValueError("收货人、手机号和详细地址均为必填项")
        user = username or "guest"
        with _SANDBOX_LOCK:
            state = self._read_state()
            addr_list = state["addresses"].setdefault(user, [])
            if is_default:
                for a in addr_list:
                    a["is_default"] = False
            aid = state["next_ids"]["address"]
            state["next_ids"]["address"] += 1
            addr = {
                "id": aid,
                "receiver": receiver.strip(),
                "phone": phone.strip(),
                "region": region.strip() or "四川省成都市",
                "detail": detail.strip(),
                "is_default": bool(is_default or len(addr_list) == 0),
            }
            addr_list.append(addr)
            self._write_state(state)
            return addr

    def delete_address(self, username: str, address_id: int) -> List[Dict[str, Any]]:
        user = username or "guest"
        with _SANDBOX_LOCK:
            state = self._read_state()
            addr_list = state["addresses"].setdefault(user, [])
            state["addresses"][user] = [a for a in addr_list if a["id"] != address_id]
            self._write_state(state)
            return copy.deepcopy(state["addresses"][user])

    # ---------- 6. 结算下单、7. 订单查看、9. 模拟支付、10. 物流与确认收货 ----------
    def checkout(self, username: str, address_id: Optional[int] = None) -> Dict[str, Any]:
        user = username or "guest"
        with _SANDBOX_LOCK:
            state = self._read_state()
            cart_summary = self._calc_cart(state, user)
            if not cart_summary["items"]:
                raise ValueError("购物车为空，无法提交结算")
            addr_list = state["addresses"].get(user, [])
            chosen_addr = None
            if address_id:
                chosen_addr = next((a for a in addr_list if a["id"] == address_id), None)
            if not chosen_addr and addr_list:
                chosen_addr = next((a for a in addr_list if a.get("is_default")), addr_list[0])
            addr_text = (
                f"{chosen_addr['receiver']} {chosen_addr['phone']} {chosen_addr['region']}{chosen_addr['detail']}"
                if chosen_addr
                else "默认自提地址（未填写收货地址）"
            )
            seq = state["next_ids"]["order"]
            state["next_ids"]["order"] += 1
            order_no = f"MALL-{datetime.now(BJ_TZ).strftime('%Y%m%d')}-{seq:04d}"
            order = {
                "order_no": order_no,
                "username": user,
                "items": cart_summary["items"],
                "subtotal": cart_summary["subtotal"],
                "discount": cart_summary["discount"],
                "payable": cart_summary["payable"],
                "coupon_code": cart_summary["coupon_code"],
                "address_text": addr_text,
                "status": "unpaid",
                "created_at": _now_str(),
                "logistics": [{"time": _now_str(), "desc": "订单已创建，等待买家完成模拟支付"}],
            }
            state["orders"].insert(0, order)
            state["carts"][user] = {"items": [], "coupon_code": ""}
            self._write_state(state)
            return copy.deepcopy(order)

    def list_orders(self, username: str) -> List[Dict[str, Any]]:
        user = username or "guest"
        with _SANDBOX_LOCK:
            return [copy.deepcopy(o) for o in self._read_state()["orders"] if o["username"] == user]

    def pay_order(self, username: str, order_no: str) -> Dict[str, Any]:
        user = username or "guest"
        with _SANDBOX_LOCK:
            state = self._read_state()
            for o in state["orders"]:
                if o["order_no"] == order_no and o["username"] == user:
                    if o["status"] != "unpaid":
                        raise ValueError("该订单已完成支付，请勿重复支付")
                    o["status"] = "shipped"
                    o["logistics"].insert(0, {"time": _now_str(), "desc": "【模拟支付成功】商家已极速发货，正交由星云快递揽收"})
                    self._write_state(state)
                    return copy.deepcopy(o)
        raise ValueError("未找到对应订单")

    def confirm_receive(self, username: str, order_no: str) -> Dict[str, Any]:
        user = username or "guest"
        with _SANDBOX_LOCK:
            state = self._read_state()
            for o in state["orders"]:
                if o["order_no"] == order_no and o["username"] == user:
                    o["status"] = "completed"
                    o["logistics"].insert(0, {"time": _now_str(), "desc": "【已签收】买家已确认收货，交易完成"})
                    self._write_state(state)
                    return copy.deepcopy(o)
        raise ValueError("未找到对应订单")


mall_sandbox_service = MallSandboxService()
