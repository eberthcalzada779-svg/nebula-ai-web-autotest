"""星云演示商城后端业务与答辩沙盒控制路由（同进程挂载于 /api/mall）。"""

from typing import Optional
from fastapi import APIRouter
from pydantic import BaseModel

from ..core_utils import ok_response, AppError
from ..services.mall_sandbox import mall_sandbox_service

router = APIRouter(prefix="/api/mall", tags=["内置星云演示商城"])


class SandboxConfigIn(BaseModel):
    ui_version: Optional[str] = None
    bug_coupon_no_discount: Optional[bool] = None
    bug_empty_password_login: Optional[bool] = None
    bug_negative_cart_qty: Optional[bool] = None


class SandboxResetIn(BaseModel):
    keep_config: bool = True


class AuthIn(BaseModel):
    username: str
    password: str = ""
    phone: str = ""


class CartAddIn(BaseModel):
    username: str = "buyer01"
    product_id: int
    quantity: int = 1


class CartUpdateIn(BaseModel):
    username: str = "buyer01"
    product_id: int
    quantity: int


class CouponApplyIn(BaseModel):
    username: str = "buyer01"
    coupon_code: str = ""


class AddressIn(BaseModel):
    username: str = "buyer01"
    receiver: str
    phone: str
    region: str = "四川省成都市"
    detail: str
    is_default: bool = True


class CheckoutIn(BaseModel):
    username: str = "buyer01"
    address_id: Optional[int] = None


class OrderActionIn(BaseModel):
    username: str = "buyer01"
    order_no: str


class ReviewIn(BaseModel):
    username: str = "buyer01"
    rating: int = 5
    content: str


@router.get("/sandbox/config")
def get_sandbox_config():
    return ok_response(mall_sandbox_service.get_config())


@router.post("/sandbox/config")
def update_sandbox_config(payload: SandboxConfigIn):
    cfg = mall_sandbox_service.update_config(
        ui_version=payload.ui_version,
        bug_coupon_no_discount=payload.bug_coupon_no_discount,
        bug_empty_password_login=payload.bug_empty_password_login,
        bug_negative_cart_qty=payload.bug_negative_cart_qty,
    )
    return ok_response(cfg, "沙盒环境配置已更新")


@router.post("/sandbox/reset")
def reset_sandbox(payload: SandboxResetIn = SandboxResetIn()):
    res = mall_sandbox_service.reset_state(keep_config=payload.keep_config)
    return ok_response(res, "演示商城沙盒数据已一键重置")


@router.post("/auth/register")
def mall_register(payload: AuthIn):
    try:
        return ok_response(mall_sandbox_service.register_user(payload.username, payload.password, payload.phone), "注册成功")
    except ValueError as exc:
        raise AppError(str(exc), code=400)


@router.post("/auth/login")
def mall_login(payload: AuthIn):
    try:
        return ok_response(mall_sandbox_service.login_user(payload.username, payload.password), "登录成功")
    except ValueError as exc:
        raise AppError(str(exc), code=400)


@router.get("/products")
def mall_products(keyword: str = "", category: str = ""):
    return ok_response(mall_sandbox_service.list_products(keyword=keyword, category=category))


@router.get("/products/{product_id}")
def mall_product_detail(product_id: int):
    try:
        return ok_response(mall_sandbox_service.get_product(product_id))
    except ValueError as exc:
        raise AppError(str(exc), code=404)


@router.post("/products/{product_id}/reviews")
def mall_add_review(product_id: int, payload: ReviewIn):
    try:
        return ok_response(
            mall_sandbox_service.add_review(product_id, payload.username, payload.rating, payload.content),
            "评价发表成功",
        )
    except ValueError as exc:
        raise AppError(str(exc), code=400)


@router.get("/coupons")
def mall_coupons():
    return ok_response(mall_sandbox_service.list_coupons())


@router.get("/cart")
def mall_get_cart(username: str = "buyer01"):
    return ok_response(mall_sandbox_service.get_cart(username))


@router.post("/cart/add")
def mall_add_cart(payload: CartAddIn):
    try:
        return ok_response(mall_sandbox_service.add_to_cart(payload.username, payload.product_id, payload.quantity), "已加入购物车")
    except ValueError as exc:
        raise AppError(str(exc), code=400)


@router.post("/cart/update")
def mall_update_cart(payload: CartUpdateIn):
    try:
        return ok_response(mall_sandbox_service.update_cart_qty(payload.username, payload.product_id, payload.quantity), "购物车数量已更新")
    except ValueError as exc:
        raise AppError(str(exc), code=400)


@router.post("/cart/coupon")
def mall_apply_coupon(payload: CouponApplyIn):
    try:
        return ok_response(mall_sandbox_service.apply_coupon(payload.username, payload.coupon_code), "优惠券状态已更新")
    except ValueError as exc:
        raise AppError(str(exc), code=400)


@router.get("/addresses")
def mall_list_addresses(username: str = "buyer01"):
    return ok_response(mall_sandbox_service.list_addresses(username))


@router.post("/addresses")
def mall_add_address(payload: AddressIn):
    try:
        return ok_response(
            mall_sandbox_service.add_address(
                payload.username, payload.receiver, payload.phone, payload.region, payload.detail, payload.is_default
            ),
            "收货地址已新增",
        )
    except ValueError as exc:
        raise AppError(str(exc), code=400)


@router.delete("/addresses/{address_id}")
def mall_delete_address(address_id: int, username: str = "buyer01"):
    return ok_response(mall_sandbox_service.delete_address(username, address_id), "收货地址已删除")


@router.post("/checkout")
def mall_checkout(payload: CheckoutIn):
    try:
        return ok_response(mall_sandbox_service.checkout(payload.username, payload.address_id), "下单成功")
    except ValueError as exc:
        raise AppError(str(exc), code=400)


@router.get("/orders")
def mall_list_orders(username: str = "buyer01"):
    return ok_response(mall_sandbox_service.list_orders(username))


@router.post("/orders/pay")
def mall_pay_order(payload: OrderActionIn):
    try:
        return ok_response(mall_sandbox_service.pay_order(payload.username, payload.order_no), "模拟支付成功，已极速发货")
    except ValueError as exc:
        raise AppError(str(exc), code=400)


@router.post("/orders/confirm")
def mall_confirm_receive(payload: OrderActionIn):
    try:
        return ok_response(mall_sandbox_service.confirm_receive(payload.username, payload.order_no), "已确认收货")
    except ValueError as exc:
        raise AppError(str(exc), code=400)
