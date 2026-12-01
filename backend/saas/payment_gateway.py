"""
用途: 商业化 Wave 2 生产级支付网关与 Webhook 签名验签层，支持 Paddle、WeChat Pay、Alipay、Stripe 的
      Checkout 会话构建、HMAC-SHA256 防重放验签、金额一致性校验与线程安全幂等防重入。
输入: 订单字典、用户字典、HTTP Webhook 原始字节载荷、请求头、查询参数及环境变量配置。
输出: 标准化 Checkout 会话字典、WebhookVerificationResult 验签结果及幂等判定布尔值。
被谁调用: backend/server.py 支付与 Webhook 路由层、tests/test_payment_gateway.py。
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
import hashlib, hmac, json, os, threading, time
from typing import Any, Dict, List, Mapping, Optional, Tuple
from urllib.parse import parse_qs, urlencode

SUPPORTED_PROVIDERS = ("paddle", "wechat", "alipay", "stripe")
REPLAY_WINDOW_SECONDS = 300
_TRUE_VALUES, _FALSE_VALUES = {"1", "true", "yes", "on"}, {"0", "false", "no", "off"}
_SECRET_ENV_MAP = {
    "paddle": "PADDLE_WEBHOOK_SECRET", "wechat": "WECHAT_WEBHOOK_SECRET",
    "alipay": "ALIPAY_WEBHOOK_SECRET", "stripe": "STRIPE_WEBHOOK_SECRET",
}
_DEFAULT_LIVE_BASES = {
    "paddle": "https://checkout.paddle.com/pay", "wechat": "https://pay.weixin.qq.com/checkout",
    "alipay": "https://openapi.alipay.com/gateway.do", "stripe": "https://checkout.stripe.com/pay",
}


@dataclass
class WebhookVerificationResult:
    """标准化 Webhook 验签与载荷解析结果。"""

    ok: bool
    provider: str
    mode: str
    order_id: str
    event_id: str
    provider_ref: str
    amount: Optional[float]
    currency: Optional[str]
    reason: str = ""


class WebhookIdempotencyGuard:
    """线程安全的 Webhook 幂等防重入守卫，按上限淘汰最旧记录。"""

    def __init__(self, max_entries: int = 2000) -> None:
        self._max_entries = max(1, int(max_entries))
        self._lock = threading.Lock()
        self._seen: "OrderedDict[str, float]" = OrderedDict()

    def check_and_mark(self, provider: str, event_id: str, order_id: str) -> bool:
        """首次投递返回 True 并记录，重复投递返回 False。"""
        prov, evt, oid = (provider or "").strip().lower(), (event_id or "").strip(), (order_id or "").strip()
        keys = [k for k in (f"{prov}:evt:{evt}" if evt else "", f"{prov}:ord:{oid}" if oid else "") if k]
        if not keys:
            return False
        with self._lock:
            if any(k in self._seen for k in keys):
                return False
            now = time.time()
            for k in keys:
                self._seen[k] = now
                self._seen.move_to_end(k)
                while len(self._seen) > self._max_entries:
                    self._seen.popitem(last=False)
            return True


def _fail(provider: str, mode: str, reason: str) -> WebhookVerificationResult:
    return WebhookVerificationResult(False, provider, mode, "", "", "", None, None, reason)


def _to_float(val: Any) -> Optional[float]:
    if val is None or val == "":
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def _hmac_sha256_hex(secret: str, message: str) -> str:
    return hmac.new(secret.encode("utf-8"), message.encode("utf-8"), hashlib.sha256).hexdigest()


def _query_first(query: Optional[Mapping[str, Any]], key: str) -> str:
    if not query or key not in query:
        return ""
    val = query[key]
    return (str(val[0]).strip() if val else "") if isinstance(val, (list, tuple)) else str(val).strip()


def _parse_payload(raw_text: str) -> Dict[str, Any]:
    text = (raw_text or "").strip()
    if not text:
        return {}
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else {}
    except json.JSONDecodeError:
        return {k: v[0] for k, v in parse_qs(text, keep_blank_values=False).items() if v}


def _parse_kv_sig(header: str, sep: str, ts_key: str, sig_key: str) -> Tuple[str, List[str]]:
    ts_raw, sigs = "", []
    for item in (header or "").split(sep):
        k, _, v = item.strip().partition("=")
        if k == ts_key:
            ts_raw = v.strip()
        elif k == sig_key and v.strip():
            sigs.append(v.strip())
    return ts_raw, sigs


def _alipay_canonical_string(payload: Mapping[str, Any]) -> str:
    parts = []
    for key in sorted(payload.keys()):
        if key in ("sign", "sign_type") or payload[key] in (None, ""):
            continue
        val = payload[key]
        val_str = json.dumps(val, ensure_ascii=False, separators=(",", ":"), sort_keys=True) if isinstance(val, (dict, list)) else str(val)
        parts.append(f"{key}={val_str}")
    return "&".join(parts)


def _check_ts_and_hmac(ts_raw: str, sigs: List[str], secret: str, signed_msg: str, now_ts: float) -> Optional[str]:
    ts_val = _to_float(ts_raw)
    if ts_val is None or not sigs:
        return "INVALID_SIGNATURE_HEADER"
    if abs(now_ts - ts_val) > REPLAY_WINDOW_SECONDS:
        return "TIMESTAMP_EXPIRED"
    expected = _hmac_sha256_hex(secret, signed_msg)
    return None if any(hmac.compare_digest(expected, s) for s in sigs) else "SIGNATURE_MISMATCH"


class PaymentGatewayManager:
    """多支付渠道 Checkout 创建、Webhook 验签与金额校验管理器。"""

    def __init__(self, env: Optional[Mapping[str, str]] = None) -> None:
        self._env = env

    def _get_env(self, key: str, default: Optional[str] = None) -> Optional[str]:
        return (os.environ if self._env is None else self._env).get(key, default)

    @property
    def mode(self) -> str:
        raw = (self._get_env("AICIVS_PAYMENT_MODE", "sandbox") or "sandbox").strip().lower()
        return "live" if raw == "live" else "sandbox"

    def _allow_sandbox_webhook(self) -> bool:
        raw = self._get_env("AICIVS_ALLOW_SANDBOX_WEBHOOK")
        if self.mode == "live":
            return raw is not None and raw.strip().lower() in _TRUE_VALUES
        return True if raw is None else raw.strip().lower() not in _FALSE_VALUES

    def _webhook_secret(self, provider: str) -> str:
        key = _SECRET_ENV_MAP.get(provider, "")
        return (self._get_env(key, "") or "").strip() if key else ""

    def create_checkout_session(
        self, order: Dict[str, Any], user: Dict[str, Any], return_url: str = ""
    ) -> Dict[str, Any]:
        """构建标准化 Checkout 会话（区分 sandbox 与 live 模式）。"""
        provider = str(order.get("provider") or "paddle").strip().lower()
        order_id = str(order.get("order_id") or "").strip()
        currency = str(order.get("currency") or "USD").strip().upper()
        amount = float(order.get("amount") or 0.0)
        session: Dict[str, Any] = {
            "mode": self.mode, "provider": provider, "order": order,
            "expires_at": int(time.time()) + 1800, "currency": currency, "amount": amount,
        }
        if self.mode == "sandbox":
            params: Dict[str, Any] = {"order_id": order_id, "sandbox": "1"}
            if return_url:
                params["return_url"] = return_url
            session["checkout_url"] = f"/api/v1/billing/webhook/{provider}?{urlencode(params)}"
            session["sandbox_confirm_url"] = f"/api/v1/billing/webhook/{provider}"
            return session

        base_url = (self._get_env(f"{provider.upper()}_CHECKOUT_BASE_URL") or _DEFAULT_LIVE_BASES.get(provider, "")).strip()
        params = {"order_id": order_id, "amount": f"{amount:.2f}", "currency": currency}
        for src_k, dst_k in (("id", "user_id"), ("email", "email")):
            if user.get(src_k):
                params[dst_k] = str(user[src_k])
        if return_url:
            params["return_url"] = return_url
        sep = "&" if "?" in base_url else "?"
        session["checkout_url"] = f"{base_url}{sep}{urlencode(params)}" if base_url else ""
        return session

    def _has_signature(self, provider: str, headers: Dict[str, str], payload: Dict[str, Any]) -> bool:
        if provider == "paddle":
            return bool(headers.get("paddle-signature"))
        if provider == "wechat":
            return any(headers.get(k) for k in ("wechatpay-signature", "wechatpay-timestamp", "wechatpay-nonce"))
        if provider == "alipay":
            return bool(headers.get("x-alipay-signature") or payload.get("sign"))
        return bool(headers.get("stripe-signature")) if provider == "stripe" else False

    def verify_webhook(
        self, provider: str, raw_body: bytes, headers: Mapping[str, str],
        query: Optional[Mapping[str, Any]] = None, now: Optional[float] = None,
    ) -> WebhookVerificationResult:
        """统一校验各渠道 Webhook 签名、防重放窗口并提取标准化交易信息。"""
        prov, mode = (provider or "").strip().lower(), self.mode
        if prov not in SUPPORTED_PROVIDERS:
            return _fail(prov, mode, "UNSUPPORTED_PROVIDER")

        norm_headers = {str(k).lower(): str(v).strip() for k, v in (headers or {}).items()}
        raw_bytes = raw_body if isinstance(raw_body, (bytes, bytearray)) else str(raw_body or "").encode("utf-8")
        raw_text = raw_bytes.decode("utf-8", errors="replace")
        payload = _parse_payload(raw_text)
        now_ts = time.time() if now is None else float(now)

        if not self._has_signature(prov, norm_headers, payload):
            if not self._allow_sandbox_webhook():
                return _fail(prov, mode, "SANDBOX_DISABLED")
            oid = str(payload.get("order_id") or payload.get("out_trade_no") or _query_first(query, "order_id")).strip()
            if not oid:
                return _fail(prov, "sandbox", "MISSING_ORDER_ID")
            evt = str(payload.get("event_id") or payload.get("id") or f"sandbox_{prov}_{oid}")
            ref = str(payload.get("provider_ref") or f"sandbox_{prov}_{int(now_ts)}")
            amt = _to_float(payload.get("amount") or payload.get("total_amount"))
            curr = str(payload.get("currency") or "").upper() or None
            return WebhookVerificationResult(True, prov, "sandbox", oid, evt, ref, amt, curr, "SANDBOX_OK")

        secret = self._webhook_secret(prov)
        if not secret:
            return _fail(prov, mode, "MISSING_WEBHOOK_SECRET")
        if prov == "paddle":
            return self._verify_paddle(secret, raw_text, norm_headers, payload, query, now_ts, mode)
        if prov == "wechat":
            return self._verify_wechat(secret, raw_text, norm_headers, payload, query, now_ts, mode)
        if prov == "alipay":
            return self._verify_alipay(secret, norm_headers, payload, query, now_ts, mode)
        return self._verify_stripe(secret, raw_text, norm_headers, payload, query, now_ts, mode)

    def _verify_paddle(self, secret: str, raw_text: str, headers: Dict[str, str], payload: Dict[str, Any], query: Optional[Mapping[str, Any]], now_ts: float, mode: str) -> WebhookVerificationResult:
        ts_raw, sigs = _parse_kv_sig(headers.get("paddle-signature", ""), ";", "ts", "h1")
        err = _check_ts_and_hmac(ts_raw, sigs, secret, f"{ts_raw}:{raw_text}", now_ts)
        if err:
            return _fail("paddle", mode, err)
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        custom = data.get("custom_data") if isinstance(data.get("custom_data"), dict) else {}
        order_id = str(custom.get("order_id") or payload.get("order_id") or _query_first(query, "order_id")).strip()
        event_id = str(payload.get("event_id") or payload.get("id") or "").strip()
        provider_ref = str(data.get("id") or payload.get("transaction_id") or event_id).strip()
        totals = (data.get("details") or {}).get("totals") if isinstance(data.get("details"), dict) else {}
        amount = _to_float((totals or {}).get("total") if isinstance(totals, dict) else None)
        if amount is None:
            amount = _to_float(data.get("amount") if data.get("amount") is not None else payload.get("amount"))
        currency = str(data.get("currency_code") or payload.get("currency") or "").upper() or None
        return WebhookVerificationResult(True, "paddle", mode, order_id, event_id, provider_ref, amount, currency, "OK")

    def _verify_wechat(self, secret: str, raw_text: str, headers: Dict[str, str], payload: Dict[str, Any], query: Optional[Mapping[str, Any]], now_ts: float, mode: str) -> WebhookVerificationResult:
        ts_raw, nonce, sig = headers.get("wechatpay-timestamp", ""), headers.get("wechatpay-nonce", ""), headers.get("wechatpay-signature", "")
        if not nonce:
            return _fail("wechat", mode, "INVALID_SIGNATURE_HEADER")
        err = _check_ts_and_hmac(ts_raw, [sig] if sig else [], secret, f"{ts_raw}\n{nonce}\n{raw_text}\n", now_ts)
        if err:
            return _fail("wechat", mode, err)
        res = payload.get("resource") if isinstance(payload.get("resource"), dict) else {}
        order_id = str(payload.get("out_trade_no") or res.get("out_trade_no") or payload.get("order_id") or _query_first(query, "order_id")).strip()
        event_id = str(payload.get("id") or payload.get("event_id") or "").strip()
        provider_ref = str(payload.get("transaction_id") or res.get("transaction_id") or event_id).strip()
        amt_raw = payload.get("amount") if payload.get("amount") is not None else res.get("amount")
        amount = _to_float(amt_raw.get("total")) if isinstance(amt_raw, dict) else _to_float(amt_raw)
        currency = str((amt_raw.get("currency") if isinstance(amt_raw, dict) else None) or payload.get("currency") or res.get("currency") or "CNY").upper()
        return WebhookVerificationResult(True, "wechat", mode, order_id, event_id, provider_ref, amount, currency, "OK")

    def _verify_alipay(self, secret: str, headers: Dict[str, str], payload: Dict[str, Any], query: Optional[Mapping[str, Any]], now_ts: float, mode: str) -> WebhookVerificationResult:
        sig = headers.get("x-alipay-signature") or str(payload.get("sign") or "").strip()
        if not sig:
            return _fail("alipay", mode, "INVALID_SIGNATURE_HEADER")
        ts_val = _to_float(headers.get("x-alipay-timestamp") or payload.get("timestamp"))
        if ts_val is not None and abs(now_ts - ts_val) > REPLAY_WINDOW_SECONDS:
            return _fail("alipay", mode, "TIMESTAMP_EXPIRED")
        if not hmac.compare_digest(_hmac_sha256_hex(secret, _alipay_canonical_string(payload)), sig):
            return _fail("alipay", mode, "SIGNATURE_MISMATCH")
        order_id = str(payload.get("out_trade_no") or payload.get("order_id") or _query_first(query, "order_id")).strip()
        event_id = str(payload.get("notify_id") or payload.get("event_id") or payload.get("trade_no") or "").strip()
        provider_ref = str(payload.get("trade_no") or payload.get("provider_ref") or event_id).strip()
        amount = _to_float(payload.get("total_amount") if payload.get("total_amount") is not None else payload.get("amount"))
        return WebhookVerificationResult(True, "alipay", mode, order_id, event_id, provider_ref, amount, str(payload.get("currency") or "CNY").upper(), "OK")

    def _verify_stripe(self, secret: str, raw_text: str, headers: Dict[str, str], payload: Dict[str, Any], query: Optional[Mapping[str, Any]], now_ts: float, mode: str) -> WebhookVerificationResult:
        ts_raw, sigs = _parse_kv_sig(headers.get("stripe-signature", ""), ",", "t", "v1")
        err = _check_ts_and_hmac(ts_raw, sigs, secret, f"{ts_raw}.{raw_text}", now_ts)
        if err:
            return _fail("stripe", mode, err)
        obj = (payload.get("data") or {}).get("object") if isinstance(payload.get("data"), dict) else {}
        obj = obj if isinstance(obj, dict) else {}
        meta = obj.get("metadata") if isinstance(obj.get("metadata"), dict) else {}
        order_id = str(meta.get("order_id") or obj.get("client_reference_id") or payload.get("order_id") or _query_first(query, "order_id")).strip()
        event_id = str(payload.get("id") or payload.get("event_id") or "").strip()
        provider_ref = str(obj.get("payment_intent") or obj.get("id") or event_id).strip()
        amount = _to_float(obj.get("amount_total") if obj.get("amount_total") is not None else obj.get("amount", payload.get("amount")))
        currency = str(obj.get("currency") or payload.get("currency") or "").upper() or None
        return WebhookVerificationResult(True, "stripe", mode, order_id, event_id, provider_ref, amount, currency, "OK")

    @staticmethod
    def validate_order_amount(
        order: Dict[str, Any], paid_amount: Optional[float], paid_currency: Optional[str]
    ) -> Tuple[bool, str]:
        """校验实付金额与币种是否与订单一致，防止低价伪造回调。"""
        if paid_amount is None:
            return False, "MISSING_PAID_AMOUNT"
        expected = _to_float(order.get("amount"))
        if expected is None:
            return False, "INVALID_ORDER_AMOUNT"
        if abs(float(paid_amount) - expected) > 0.01:
            return False, "AMOUNT_MISMATCH"
        o_curr, p_curr = str(order.get("currency") or "").strip().upper(), str(paid_currency or "").strip().upper()
        if o_curr and p_curr and o_curr != p_curr:
            return False, "CURRENCY_MISMATCH"
        return True, "OK"
