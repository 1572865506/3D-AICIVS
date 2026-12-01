"""
用途: 商业化 Wave 2 支付网关与 Webhook 签名验签层单元测试，覆盖四渠道签名验签、防重放、
      沙盒禁用策略、金额一致性校验、线程安全幂等守卫与 Checkout 会话构建。
输入: pytest 测试用例夹具与模拟签名载荷。
输出: pytest 断言通过状态。
被谁调用: pytest tests/test_payment_gateway.py -q。
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import hmac
import json
from typing import Dict

from backend.saas.payment_gateway import (
    PaymentGatewayManager,
    WebhookIdempotencyGuard,
    _alipay_canonical_string,
)


def _sign(secret: str, msg: str) -> str:
    return hmac.new(secret.encode("utf-8"), msg.encode("utf-8"), hashlib.sha256).hexdigest()


def _manager(extra_env: Dict[str, str] | None = None) -> PaymentGatewayManager:
    env = {
        "AICIVS_PAYMENT_MODE": "live",
        "PADDLE_WEBHOOK_SECRET": "sec_paddle_test",
        "WECHAT_WEBHOOK_SECRET": "sec_wechat_test",
        "ALIPAY_WEBHOOK_SECRET": "sec_alipay_test",
        "STRIPE_WEBHOOK_SECRET": "sec_stripe_test",
        "PADDLE_CHECKOUT_BASE_URL": "https://pay.example.com/paddle",
    }
    if extra_env:
        env.update(extra_env)
    return PaymentGatewayManager(env=env)


def test_paddle_verify_pass_tamper_and_replay():
    mgr = _manager()
    now = 1700000500.0
    ts = "1700000400"
    payload = {
        "event_id": "evt_pad_1",
        "data": {
            "id": "txn_pad_99",
            "currency_code": "USD",
            "amount": 49.0,
            "custom_data": {"order_id": "ord_pad_001"},
        },
    }
    raw = json.dumps(payload).encode("utf-8")
    sig = _sign("sec_paddle_test", f"{ts}:{raw.decode('utf-8')}")
    res = mgr.verify_webhook("paddle", raw, {"Paddle-Signature": f"ts={ts};h1={sig}"}, {}, now=now)
    assert res.ok is True
    assert res.order_id == "ord_pad_001"
    assert res.event_id == "evt_pad_1"
    assert res.provider_ref == "txn_pad_99"
    assert res.amount == 49.0 and res.currency == "USD"

    tampered = raw.replace(b"49.0", b"1.0")
    bad = mgr.verify_webhook("paddle", tampered, {"Paddle-Signature": f"ts={ts};h1={sig}"}, {}, now=now)
    assert bad.ok is False and bad.reason == "SIGNATURE_MISMATCH"

    old_ts = str(int(now) - 301)
    old_sig = _sign("sec_paddle_test", f"{old_ts}:{raw.decode('utf-8')}")
    expired = mgr.verify_webhook("paddle", raw, {"Paddle-Signature": f"ts={old_ts};h1={old_sig}"}, {}, now=now)
    assert expired.ok is False and expired.reason == "TIMESTAMP_EXPIRED"


def test_wechat_verify_pass_tamper_and_replay():
    mgr = _manager()
    now = 1700001000.0
    ts, nonce = "1700000900", "nonce_abc"
    payload = {"id": "evt_wx_1", "out_trade_no": "ord_wx_001", "transaction_id": "wx_tx_1", "amount": 249.0, "currency": "CNY"}
    raw = json.dumps(payload).encode("utf-8")
    sig = _sign("sec_wechat_test", f"{ts}\n{nonce}\n{raw.decode('utf-8')}\n")
    headers = {"Wechatpay-Timestamp": ts, "Wechatpay-Nonce": nonce, "Wechatpay-Signature": sig}

    res = mgr.verify_webhook("wechat", raw, headers, {}, now=now)
    assert res.ok is True and res.order_id == "ord_wx_001" and res.event_id == "evt_wx_1" and res.amount == 249.0

    bad = mgr.verify_webhook("wechat", raw.replace(b"249.0", b"1.0"), headers, {}, now=now)
    assert bad.ok is False and bad.reason == "SIGNATURE_MISMATCH"

    expired = mgr.verify_webhook("wechat", raw, headers, {}, now=now + 400)
    assert expired.ok is False and expired.reason == "TIMESTAMP_EXPIRED"


def test_alipay_verify_pass_tamper_and_replay():
    mgr = _manager()
    now = 1700002000.0
    payload = {
        "notify_id": "evt_ali_1",
        "out_trade_no": "ord_ali_001",
        "trade_no": "20261201ali999",
        "total_amount": "249.00",
        "timestamp": "1700001900",
    }
    sig = _sign("sec_alipay_test", _alipay_canonical_string(payload))
    signed_payload = {**payload, "sign": sig, "sign_type": "HMAC-SHA256"}
    raw = json.dumps(signed_payload).encode("utf-8")

    res = mgr.verify_webhook("alipay", raw, {}, {}, now=now)
    assert res.ok is True and res.order_id == "ord_ali_001" and res.provider_ref == "20261201ali999" and res.amount == 249.0

    tampered = json.dumps({**signed_payload, "total_amount": "1.00"}).encode("utf-8")
    bad = mgr.verify_webhook("alipay", tampered, {}, {}, now=now)
    assert bad.ok is False and bad.reason == "SIGNATURE_MISMATCH"

    expired = mgr.verify_webhook("alipay", raw, {}, {}, now=now + 400)
    assert expired.ok is False and expired.reason == "TIMESTAMP_EXPIRED"


def test_stripe_verify_pass_tamper_and_replay():
    mgr = _manager()
    now = 1700003000.0
    ts = "1700002950"
    payload = {
        "id": "evt_str_1",
        "data": {
            "object": {
                "id": "cs_test_1",
                "payment_intent": "pi_123",
                "amount_total": 49.0,
                "currency": "usd",
                "metadata": {"order_id": "ord_str_001"},
            }
        },
    }
    raw = json.dumps(payload).encode("utf-8")
    sig = _sign("sec_stripe_test", f"{ts}.{raw.decode('utf-8')}")
    res = mgr.verify_webhook("stripe", raw, {"Stripe-Signature": f"t={ts},v1={sig}"}, {}, now=now)
    assert res.ok is True and res.order_id == "ord_str_001" and res.provider_ref == "pi_123" and res.currency == "USD"

    bad = mgr.verify_webhook("stripe", raw.replace(b"49.0", b"0.5"), {"Stripe-Signature": f"t={ts},v1={sig}"}, {}, now=now)
    assert bad.ok is False and bad.reason == "SIGNATURE_MISMATCH"

    expired = mgr.verify_webhook("stripe", raw, {"Stripe-Signature": f"t={ts},v1={sig}"}, {}, now=now + 400)
    assert expired.ok is False and expired.reason == "TIMESTAMP_EXPIRED"


def test_sandbox_disabled_in_live_and_flag_off():
    raw = json.dumps({"order_id": "ord_sbx_1", "amount": 249.0, "currency": "CNY"}).encode("utf-8")
    live_mgr = PaymentGatewayManager(env={"AICIVS_PAYMENT_MODE": "live"})
    res_live = live_mgr.verify_webhook("wechat", raw, {}, {"sandbox": ["1"]})
    assert res_live.ok is False and res_live.reason == "SANDBOX_DISABLED"

    off_mgr = PaymentGatewayManager(env={"AICIVS_PAYMENT_MODE": "sandbox", "AICIVS_ALLOW_SANDBOX_WEBHOOK": "0"})
    res_off = off_mgr.verify_webhook("wechat", raw, {}, {"sandbox": ["1"]})
    assert res_off.ok is False and res_off.reason == "SANDBOX_DISABLED"

    ok_mgr = PaymentGatewayManager(env={"AICIVS_PAYMENT_MODE": "sandbox"})
    res_ok = ok_mgr.verify_webhook("wechat", raw, {}, {"sandbox": ["1"]})
    assert res_ok.ok is True and res_ok.mode == "sandbox" and res_ok.order_id == "ord_sbx_1"


def test_validate_order_amount_blocks_underpayment_and_currency_mismatch():
    order = {"order_id": "ord_1", "amount": 249.0, "currency": "CNY"}
    ok, reason = PaymentGatewayManager.validate_order_amount(order, 249.0, "CNY")
    assert ok is True and reason == "OK"

    low_ok, low_reason = PaymentGatewayManager.validate_order_amount(order, 1.0, "CNY")
    assert low_ok is False and low_reason == "AMOUNT_MISMATCH"

    curr_ok, curr_reason = PaymentGatewayManager.validate_order_amount(order, 249.0, "USD")
    assert curr_ok is False and curr_reason == "CURRENCY_MISMATCH"


def test_idempotency_guard_concurrency_and_eviction():
    guard = WebhookIdempotencyGuard(max_entries=10)
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: guard.check_and_mark("paddle", "evt_dup", "ord_dup"), range(20)))
    assert results.count(True) == 1
    assert results.count(False) == 19
    assert guard.check_and_mark("paddle", "evt_new", "ord_dup") is False


def test_create_checkout_session_sandbox_and_live():
    order = {"order_id": "ord_chk_1", "provider": "paddle", "amount": 49.0, "currency": "USD"}
    user = {"id": "u_1", "email": "buyer@example.com"}

    sbx = PaymentGatewayManager(env={"AICIVS_PAYMENT_MODE": "sandbox"}).create_checkout_session(order, user)
    assert sbx["mode"] == "sandbox"
    assert "sandbox=1" in sbx["checkout_url"]
    assert sbx["sandbox_confirm_url"] == "/api/v1/billing/webhook/paddle"
    assert sbx["amount"] == 49.0 and sbx["currency"] == "USD" and sbx["expires_at"] > 0

    live = _manager().create_checkout_session(order, user, return_url="https://app.example.com/done")
    assert live["mode"] == "live"
    assert live["checkout_url"].startswith("https://pay.example.com/paddle?")
    assert "sandbox_confirm_url" not in live
    assert "return_url=" in live["checkout_url"]
