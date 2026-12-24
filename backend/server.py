"""
3D-AICIVS High-Performance Python 3 API & Static File Server
Hosts the REST API endpoints:
- POST /api/v1/pack
- GET /api/v1/health
And serves front-end static files (index.html, assets, etc.)
"""

import sys
import os
import json
import time
import threading
import traceback
from typing import Any, Dict, List, Optional
from http.server import HTTPServer, SimpleHTTPRequestHandler
from socketserver import ThreadingMixIn
from urllib.parse import parse_qs, urlparse

# Add backend directory to sys.path
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)
sys.path.insert(0, os.path.join(BASE_DIR, 'backend'))

from industrial_packer import IndustrialSmartContainerPacker
from solver_v2.api.adapter import InputAdapter, OutputAdapter
from backend.api.service import DEFAULT_LOADING_API
from backend.api.orders import OrderPlanService, parse_order_payload
from backend.api.error_response import classify_api_exception
from backend.api.security import (
    allowed_cors_origin, is_allowed_static_path, is_authorized)
from backend.api.admin_api import handle_admin_request
from backend.api.account_api import handle_account_request
from backend.feedback import EditStore, suggest_edits, validate_layout
from backend.api.job_queue import AsyncSolveQueue, QueueFullError, STATUS_QUEUED, UnifiedSolveGate
# 统一单柜求解管线（内部经 solver_dispatch 路由至 RSISolverFacade / solve_with_engine）
from backend.api.pack_pipeline import (
    PackPipelineError, parse_pack_request, run_sync_pack, submit_async_pack,
)
from backend.api.request_limits import (
    MAX_BODY_BYTES, SolveGate, validate_alternative_budget,
    validate_alternative_profiles, validate_alternatives,
    validate_manifest_size, validate_seed, validate_time_budget)
from backend.solver_v2.loading.sequence_planner import compute_loading_order
from backend.api.export_report import build_loading_excel, build_loading_pdf, normalize_options
from backend.saas import (
    AdminStore, authenticate_admin, authenticate_request, create_jwt, get_plan,
    hash_password, list_catalog, normalize_locale, t, verify_password)
from backend.saas.payment_gateway import PaymentGatewayManager, WebhookIdempotencyGuard
from backend.saas.manifests import ManifestStore

ANNOTATIONS_DIR = os.path.join(BASE_DIR, 'data', 'annotations')
ANNOTATIONS_FILE = os.path.join(ANNOTATIONS_DIR, 'annotations.jsonl')

# 全局并发异步作业队列（默认 2~4 worker、64 排队深度、Idempotency-Key 去重）
SOLVE_QUEUE = AsyncSolveQueue()
# 统一求解并发闸门：与 SOLVE_QUEUE 共享同一套并发槽位池与背压机制
SOLVE_GATE = UnifiedSolveGate(SOLVE_QUEUE.slot_pool)
# 订单多柜并发闸门：共享同一槽位池且允许并发至 max_workers
ORDER_SOLVE_GATE = UnifiedSolveGate(SOLVE_QUEUE.slot_pool, max_concurrent=SOLVE_QUEUE.max_workers)
# AdminStore 是 SaaSStore 的子类：同一连接既服务租户侧，也提供后台聚合查询
SAAS_STORE = AdminStore()
# 用户货单库：登录用户保存 / 载入 / 删除自己的货单，避免每次重新导入 Excel
MANIFEST_STORE = ManifestStore()
# 商业化支付网关与 Webhook 幂等防重入守卫（支持 Paddle/WeChat/Alipay/Stripe）
PAYMENT_GATEWAY = PaymentGatewayManager()
WEBHOOK_GUARD = WebhookIdempotencyGuard()
# P2：人工编辑事件库（本地 SQLite；SaaS 下走管理员守卫）
EDIT_STORE = EditStore()
# 订单级多柜规划：异步任务 + 复用 LoadingAPIService 的 3D job。
ORDER_PLAN_SERVICE = OrderPlanService(gate=ORDER_SOLVE_GATE)


def _saas_mode_enabled() -> bool:
    return os.environ.get('AICIVS_SAAS_MODE', '0').strip() == '1'


def _has_saas_auth_header(headers) -> bool:
    if headers.get('X-API-Key'):
        return True
    auth = (headers.get('Authorization') or '').strip()
    return auth.lower().startswith('bearer ') and not (os.environ.get('AICIVS_API_TOKEN') or '').strip()


def _safe_user(user: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in user.items() if k != 'password_hash'}


_VALID_PALLET_MODES = ('EUR_EPAL', 'US_GMA', 'ISO_1100')


def _parse_pallet_params(payload: Dict[str, Any]) -> tuple:
    """解析请求中的托盘化参数（palletMode / palletDoubleStack）。"""
    raw_mode = payload.get('palletMode')
    if raw_mode is None:
        raw_mode = payload.get('pallet_mode')
    mode_norm = str(raw_mode or '').strip().upper()
    if mode_norm in ('', 'NONE', 'OFF', 'FALSE'):
        pallet_mode = None
    elif mode_norm in _VALID_PALLET_MODES:
        pallet_mode = mode_norm
    else:
        raise ValueError(f"不支持的 palletMode '{raw_mode}'，可选: none, {', '.join(_VALID_PALLET_MODES)}")

    raw_double = payload.get('palletDoubleStack')
    if raw_double is None:
        raw_double = payload.get('pallet_double_stack')
    if raw_double is None:
        allow_double_stack = True
    elif isinstance(raw_double, str):
        allow_double_stack = raw_double.strip().lower() not in ('false', '0', 'no', 'off')
    else:
        allow_double_stack = bool(raw_double)
    return pallet_mode, allow_double_stack


def _estimate_raw_unit_weight_kg(item: Dict[str, Any]) -> float:
    """估算原始货单条目的单箱重量（kg），与 InputAdapter 语义对齐。"""
    src = item.get('source') if isinstance(item.get('source'), dict) else item
    raw_w = src.get('weight', src.get('weightKg', item.get('weight', item.get('weightKg'))))
    if raw_w is None:
        return 0.0
    try:
        w = float(raw_w)
    except (TypeError, ValueError):
        return 0.0
    return w if w > 0 else 0.0


def _apply_industrial_tolerance_preset(
    raw_container: Any,
    raw_manifest: Any,
    preset: Any,
) -> tuple:
    """应用 M2 工业工艺公差快捷档位（standard 默认零改动；forklift_bulge 注入叉车顶隙/纸箱鼓胀/重货人工举升限高）。"""
    preset_norm = str(preset or 'standard').strip().lower()
    if preset_norm != 'forklift_bulge':
        return raw_container, raw_manifest

    container_out = dict(raw_container) if isinstance(raw_container, dict) else {}
    if (
        container_out.get('topForkliftClearanceM') is None
        and container_out.get('top_forklift_clearance_m') is None
    ):
        container_out['top_forklift_clearance_m'] = 0.05

    manifest_out = []
    for raw_item in (raw_manifest or []):
        if not isinstance(raw_item, dict):
            manifest_out.append(raw_item)
            continue
        item_out = dict(raw_item)
        src = item_out.get('source') if isinstance(item_out.get('source'), dict) else item_out
        prof = item_out.get('cargoProfile') or src.get('cargoProfile') or {}
        geom_prof = prof.get('geometryPolicy') if isinstance(prof, dict) else {}
        hand_prof = prof.get('handlingPolicy') if isinstance(prof, dict) else {}

        has_bulge = any(
            v is not None for v in (
                item_out.get('bulgeXyM'), item_out.get('bulge_xy_m'),
                src.get('bulgeXyM'), src.get('bulge_xy_m'),
                (geom_prof or {}).get('bulgeXyM'), (geom_prof or {}).get('bulge_xy_m'),
            )
        )
        if not has_bulge:
            item_out['bulge_xy_m'] = 0.005

        has_manual_lift = any(
            v is not None for v in (
                item_out.get('maxManualLiftZM'), item_out.get('max_manual_lift_z_m'),
                src.get('maxManualLiftZM'), src.get('max_manual_lift_z_m'),
                (hand_prof or {}).get('maxManualLiftZM'), (hand_prof or {}).get('max_manual_lift_z_m'),
            )
        )
        if not has_manual_lift and _estimate_raw_unit_weight_kg(item_out) >= 25.0:
            item_out['max_manual_lift_z_m'] = 1.50

        manifest_out.append(item_out)

    return container_out, manifest_out


def _build_palletized_solver_solution(pallet_res, container_spec, allow_double_stack: bool):
    """将两阶段托盘化求解结果转换为标准 SolverSolution 与 metrics.palletization 元数据。"""
    from backend.solver_v2.solver.baseline_solver import SolverSolution, SolverTelemetry
    from backend.solver_v2.validation.types import ValidationResult

    inner_sol = pallet_res.solver_solution
    telemetry = inner_sol.telemetry if inner_sol is not None else SolverTelemetry()
    validation_result = pallet_res.validation_result or ValidationResult(is_valid=True, violations=[])
    total_gross_weight = (
        round(sum(float(b.get('gross_weight_kg', 0.0)) for b in pallet_res.pallet_bases), 2)
        if pallet_res.pallet_bases
        else round(sum(float(p.weight_kg) for p in pallet_res.placements), 2)
    )
    solution = SolverSolution(
        status=pallet_res.status,
        container=container_spec,
        placements=list(pallet_res.placements),
        placed_count=len(pallet_res.placements),
        unplaced_count=sum(int(v) for v in (pallet_res.unplaced_skus or {}).values()),
        volume_utilization_pct=float(pallet_res.utilization),
        total_weight_kg=total_gross_weight,
        validation_result=validation_result,
        telemetry=telemetry,
    )
    palletization_meta = {
        'enabled': True,
        'pallet_code': pallet_res.pallet_spec.code,
        'pallet_name': pallet_res.pallet_spec.name,
        'allow_double_stack': bool(allow_double_stack),
        'pallet_count': int(pallet_res.pallet_count),
        'pallet_bases': list(pallet_res.pallet_bases),
        'unwrapped_issues': list(pallet_res.unwrapped_issues),
    }
    return solution, palletization_meta


def _build_default_solver(container_spec):
    """根据统一分发规则返回默认生产求解器（向后兼容旧调用点）。"""
    from backend.api.solver_dispatch import create_solver_for_mode
    solver, plan = create_solver_for_mode(container_spec)
    return solver, plan.solver_name


def _build_v2_engine_solver_solution(engine_plan, container_spec, cargo_skus):
    """将通用引擎 (rsi/v2/auto) 的 EnginePlan 包装为标准 SolverSolution。"""
    from backend.api.solver_dispatch import engine_plan_to_solver_solution
    return engine_plan_to_solver_solution(engine_plan, container_spec, cargo_skus)

def _shadow_plan_ranker(plans: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """P1 影子排序：只读候选 meta，返回模型推荐；默认关闭，不改变交付方案。

    环境变量：
      AICIVS_PLAN_RANKER=1        使用 data/models/plan_ranker.json
      AICIVS_PLAN_RANKER=<path>   使用指定模型文件
    """
    raw = (os.environ.get('AICIVS_PLAN_RANKER') or '').strip()
    if not raw:
        return None
    path = os.path.join(BASE_DIR, 'data', 'models', 'plan_ranker.json') if raw == '1' else raw
    try:
        from backend.solver_v2.evaluation.plan_ranker import load_ranker, shadow_rank
        return shadow_rank(plans, load_ranker(path))
    except Exception as exc:
        return {'enabled': False, 'reason': 'RANKER_ERROR', 'detail': str(exc)}


def get_annotations(filter_solution_id=None, filter_rating=None):
    if not os.path.exists(ANNOTATIONS_FILE):
        return []
    results = []
    with open(ANNOTATIONS_FILE, 'r', encoding='utf-8') as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
                if filter_solution_id and rec.get('solutionId') != filter_solution_id:
                    continue
                if filter_rating and rec.get('rating') != filter_rating:
                    continue
                results.append(rec)
            except Exception:
                pass
    return results

def save_annotation(payload):
    os.makedirs(ANNOTATIONS_DIR, exist_ok=True)
    ann_id = payload.get('annotationId') or f"ann_{int(time.time()*1000)}_{os.urandom(3).hex()}"
    payload['annotationId'] = ann_id
    if 'timestamp' not in payload:
        payload['timestamp'] = time.time()
    with open(ANNOTATIONS_FILE, 'a', encoding='utf-8') as f:
        f.write(json.dumps(payload, ensure_ascii=False) + '\n')
    return payload

class ThreadedHTTPServer(ThreadingMixIn, HTTPServer):
    """Handle requests in a separate thread."""
    daemon_threads = True

class AICIVSRequestHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        # Set workspace root as document directory
        super().__init__(*args, directory=BASE_DIR, **kwargs)

    def _send_cors_headers(self):
        origin = allowed_cors_origin(self.headers.get('Origin'))
        if origin:
            self.send_header('Access-Control-Allow-Origin', origin)
            self.send_header('Vary', 'Origin')
        self.send_header('Access-Control-Allow-Methods', 'GET, POST, PATCH, OPTIONS')
        self.send_header('Access-Control-Allow-Headers', 'Content-Type, Authorization, X-API-Key, X-Locale, Idempotency-Key')

    def _send_no_cache_headers(self):
        """Prevent browser from caching HTML files so edits are always picked up."""
        self.send_header('Cache-Control', 'no-cache, no-store, must-revalidate')
        self.send_header('Pragma', 'no-cache')
        self.send_header('Expires', '0')

    def _request_authorized(self) -> bool:
        """AICIVS_API_TOKEN 设置后，所有 /api/ 请求（health 除外）需 Bearer Token。"""
        token = (os.environ.get('AICIVS_API_TOKEN') or '').strip()
        if not token or not self.path.startswith('/api/'):
            return True
        return is_authorized(self.headers.get('Authorization'), token)

    def _reject_unauthorized(self):
        self.send_response(401)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.end_headers()
        body = {'success': False, 'code': 'UNAUTHORIZED',
                'error': '缺少或无效的 Authorization Bearer Token',
                'category': 'AUTH', 'retryable': False}
        self.wfile.write(json.dumps(body, ensure_ascii=False).encode('utf-8'))

    def _internal_guard(self) -> bool:
        """内部接口（harness / learning / annotations）守卫。

        本机无认证模式保持开放；SaaS 模式或携带认证头时必须是 active admin。
        返回 True 表示已写出拒绝响应，调用方应立即 return。
        """
        if not (_saas_mode_enabled() or _has_saas_auth_header(self.headers)):
            return False
        admin, err = authenticate_admin(self.headers, SAAS_STORE)
        if err is None and admin is not None:
            return False
        status = 403 if err in ('ADMIN_REQUIRED', 'ACCOUNT_DISABLED') else 401
        self._saas_error(status, err or 'AUTH_REQUIRED', self._req_locale(admin))
        return True

    def _send_json(self, status: int, data: Dict[str, Any], extra_headers: Optional[Dict[str, str]] = None):
        body = json.dumps(data, ensure_ascii=False).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _send_bytes(
        self,
        status: int,
        data: bytes,
        content_type: str,
        filename: Optional[str] = None,
    ):
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(data)))
        if filename:
            self.send_header('Content-Disposition', f'attachment; filename="{filename}"')
        self.end_headers()
        self.wfile.write(data)

    def _read_raw_body(self, max_bytes: int = 2 * 1024 * 1024) -> bytes:
        length = int(self.headers.get('Content-Length', 0) or 0)
        if length <= 0:
            return b''
        if length > max_bytes:
            raise ValueError("PAYLOAD_TOO_LARGE")
        return self.rfile.read(length)

    def _read_json_body(self, max_bytes: int = 2 * 1024 * 1024) -> Dict[str, Any]:
        raw = self._read_raw_body(max_bytes=max_bytes)
        return json.loads(raw.decode('utf-8')) if raw else {}

    def _req_locale(self, user: Optional[Dict[str, Any]] = None) -> str:
        raw = self.headers.get('X-Locale') or (user or {}).get('locale') or self.headers.get('Accept-Language')
        return normalize_locale(raw)

    def _saas_error(self, status: int, code: str, locale: str = "zh-CN", **kwargs):
        self._send_json(status, {
            'success': False,
            'code': code,
            'error': t(code, locale, **kwargs),
            'i18n': {
                'zh-CN': t(code, 'zh-CN', **kwargs),
                'en-US': t(code, 'en-US', **kwargs),
            },
        })

    def do_OPTIONS(self):
        self.send_response(200)
        self.end_headers()

    def do_PATCH(self):
        if not self._request_authorized():
            self._reject_unauthorized()
            return
        parsed_url = urlparse(self.path)
        path_only = parsed_url.path
        if path_only.startswith('/api/v1/admin/'):
            handle_admin_request(self, 'PATCH', path_only, parse_qs(parsed_url.query), SAAS_STORE)
            return
        if path_only == '/api/v1/auth/me':
            user, err = authenticate_request(self.headers, SAAS_STORE)
            if err or not user:
                self._saas_error(401, err or 'AUTH_REQUIRED', self._req_locale())
                return
            try:
                body = self._read_json_body()
                updated = SAAS_STORE.update_user_prefs(
                    user['id'],
                    region=body.get('region'),
                    locale=normalize_locale(body['locale']) if body.get('locale') else None,
                    unit_system=body.get('unit_system'),
                )
                self._send_json(200, {
                    'success': True,
                    'user': _safe_user(updated or user),
                    'quota': SAAS_STORE.get_quota_summary(user['id']),
                })
            except Exception as exc:
                self._saas_error(400, 'INVALID_INPUT', self._req_locale(user), detail=str(exc))
            return
        # 消费未读完的 POST 请求体后再返回 404 JSON，避免 Safari 等浏览器因 TCP RST 报 Load failed 无法触发回退
        try:
            _unread_len = int(self.headers.get('Content-Length') or 0)
            if 0 < _unread_len <= MAX_BODY_BYTES:
                self.rfile.read(_unread_len)
        except Exception:
            pass
        self._send_json(404, {'success': False, 'code': 'NOT_FOUND', 'error': 'Not Found'})

    def end_headers(self):
        """Inject no-cache and CORS for all responses."""
        self._send_no_cache_headers()
        self._send_cors_headers()
        super().end_headers()

    def do_HEAD(self):
        if self.path in ('/api/v1/pack', '/api/v2/pack', '/api/v1/loading/jobs'):
            self.send_response(200)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            if self.path == '/api/v2/pack':
                self.send_header('X-Solver-Version', 'v2.0.0')
            self.end_headers()
            return
        if self.path in ('/api/v1/health', '/api/v2/health', '/api/v1/loading/health'):
            self.send_response(200)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            if self.path == '/api/v2/health':
                self.send_header('X-Solver-Version', 'v2.0.0')
            self.end_headers()
            return
        if not self._request_authorized():
            self._reject_unauthorized()
            return
        parsed_head = urlparse(self.path)
        if parsed_head.path == '/design-system.html':
            target = '/frontend/design-system.html' + (('?' + parsed_head.query) if parsed_head.query else '')
            self.send_response(302)
            self.send_header('Location', target)
            self.end_headers()
            return
        if not is_allowed_static_path(self.path, BASE_DIR):
            self.send_error(404, "Not Found")
            return
        super().do_HEAD()

    def do_GET(self):
        if self.path in ('/api/v1/health', '/api/v2/health', '/api/v1/loading/health'):
            self.send_response(200)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            if self.path == '/api/v2/health':
                self.send_header('X-Solver-Version', 'v2.0.0')
            self.end_headers()
            from backend.api.solver_dispatch import get_runtime_health_meta
            health_data = {
                'status': 'ok',
                'service': '3D-AICIVS Industrial Packing Kernel (Python 3)',
                'version': '2.0.0',
                'solvers': ['v1-industrial', 'v2-cleanroom'],
                'timestamp': time.time(),
                **get_runtime_health_meta(),
            }
            self.wfile.write(json.dumps(health_data).encode('utf-8'))
            return

        if not self._request_authorized():
            self._reject_unauthorized()
            return

        parsed_url = urlparse(self.path)
        path_only = parsed_url.path

        # 运营后台（/api/v1/admin/*）
        if path_only.startswith('/api/v1/admin/'):
            handle_admin_request(self, 'GET', path_only, parse_qs(parsed_url.query), SAAS_STORE)
            return

        # 前台用户中心（/api/v1/account/*）
        if path_only.startswith('/api/v1/account/'):
            handle_account_request(self, 'GET', path_only, parse_qs(parsed_url.query), SAAS_STORE)
            return

        # 用户货单库（需登录）：列表与详情
        if path_only == '/api/v1/manifests' or path_only.startswith('/api/v1/manifests/'):
            user, err = authenticate_request(self.headers, SAAS_STORE)
            if err or not user:
                self._saas_error(401, err or 'AUTH_REQUIRED', self._req_locale())
                return
            try:
                manifest_id = path_only[len('/api/v1/manifests'):].strip('/')
                if not manifest_id:
                    self._send_json(200, {
                        'success': True,
                        'manifests': MANIFEST_STORE.list(user['id']),
                        'limit': MANIFEST_STORE.count(user['id']),
                    })
                    return
                if '/' in manifest_id:
                    self._saas_error(404, 'MANIFEST_NOT_FOUND', self._req_locale(user))
                    return
                record = MANIFEST_STORE.get(user['id'], manifest_id)
                if not record:
                    self._saas_error(404, 'MANIFEST_NOT_FOUND', self._req_locale(user))
                    return
                self._send_json(200, {'success': True, 'manifest': record})
            except Exception as exc:
                self._saas_error(400, 'INVALID_INPUT', self._req_locale(user), detail=str(exc))
            return

        # 商业化异步求解作业：查询状态、排队位置、耗时与结果链接
        if path_only.startswith('/api/v1/jobs/'):
            if _saas_mode_enabled() or _has_saas_auth_header(self.headers):
                _user, _err = authenticate_request(self.headers, SAAS_STORE)
                if _err or not _user:
                    self._saas_error(401, _err or 'AUTH_REQUIRED', self._req_locale())
                    return
            _job_id = path_only[len('/api/v1/jobs/'):].strip('/')
            if not _job_id or '/' in _job_id:
                self._send_json(404, {'success': False, 'code': 'JOB_NOT_FOUND',
                                      'error': '作业不存在'})
                return
            _job_info = SOLVE_QUEUE.get_job(_job_id)
            if not _job_info:
                self._send_json(404, {'success': False, 'code': 'JOB_NOT_FOUND',
                                      'error': '作业不存在'})
                return
            self._send_json(200, {'success': True, **_job_info})
            return

        # 订单级多柜规划：查询任务/结果（每柜 3D 仍走 /api/v1/loading/{solutionId}）
        if path_only.startswith('/api/v1/orders/'):
            if _saas_mode_enabled() or _has_saas_auth_header(self.headers):
                _user, _err = authenticate_request(self.headers, SAAS_STORE)
                if _err or not _user:
                    self._saas_error(401, _err or 'AUTH_REQUIRED', self._req_locale())
                    return
            _order_id = path_only[len('/api/v1/orders/'):].strip('/')
            if not _order_id or '/' in _order_id:
                self._send_json(404, {'success': False, 'code': 'ORDER_NOT_FOUND',
                                      'error': '订单不存在'})
                return
            _record = ORDER_PLAN_SERVICE.get(_order_id)
            if not _record:
                self._send_json(404, {'success': False, 'code': 'ORDER_NOT_FOUND',
                                      'error': '订单不存在'})
                return
            self._send_json(200, {'success': True, **_record})
            return

        # SaaS 鉴权、计费目录与分享只读路由
        if path_only == '/api/v1/auth/me':
            user, err = authenticate_request(self.headers, SAAS_STORE)
            if err or not user:
                self._saas_error(401, err or 'AUTH_REQUIRED', self._req_locale())
                return
            self._send_json(200, {
                'success': True,
                'user': _safe_user(user),
                'quota': SAAS_STORE.get_quota_summary(user['id']),
            })
            return

        if path_only == '/api/v1/saas/config':
            # 前端据此判断是否启用 SaaS 权益门禁（本机模式保持全功能）
            catalog = list_catalog()
            self._send_json(200, {
                'success': True,
                'saas_mode': _saas_mode_enabled(),
                'plans': catalog['plans'],
                'credit_packs': catalog['credit_packs'],
            })
            return

        if path_only == '/api/v1/billing/plans':
            query = parse_qs(parsed_url.query)
            currency = query.get('currency', [None])[0]
            self._send_json(200, {'success': True, **list_catalog(currency)})
            return

        if path_only.startswith('/api/v1/share/'):
            token = path_only[len('/api/v1/share/'):].strip('/')
            share = SAAS_STORE.get_share_link(token) if token else None
            if not share:
                self._saas_error(404, 'SHARE_NOT_FOUND', self._req_locale())
                return
            self._send_json(200, {'success': True, 'share': share})
            return

        # 测试平台专用 API 路由
        # P2 编辑会话结果（自动 vs 人工最终）
        if path_only == '/api/v1/feedback/edit-sessions':
            if self._internal_guard():
                return
            self._send_json(200, {'success': True, 'sessions': EDIT_STORE.list_edit_sessions(200)})
            return

        # P0 采用反馈（显式/隐式候选选择）
        if path_only == '/api/v1/feedback/plan-adoptions':
            if self._internal_guard():
                return
            self._send_json(200, {'success': True, 'adoptions': EDIT_STORE.list_plan_feedback(200)})
            return

        # P2/P3 反馈汇总（只读）
        if path_only == '/api/v1/feedback/summary':
            if self._internal_guard():
                return
            self._send_json(200, {'success': True, 'edits': EDIT_STORE.summary()})
            return

        # P2 人工编辑事件查询
        if path_only == '/api/v1/feedback/edits':
            if self._internal_guard():
                return
            q = parse_qs(parsed_url.query)
            plan_id = (q.get('planId') or q.get('plan_id') or [''])[0]
            limit = (q.get('limit') or ['100'])[0]
            try:
                limit_n = int(limit)
            except ValueError:
                limit_n = 100
            self._send_json(200, {'success': True, 'events': EDIT_STORE.list_events(plan_id, limit_n)})
            return

        # 内部工具：测试看板 / 自学习 / 专家标注（SaaS 下仅管理员）
        if path_only.startswith(('/api/v1/harness/', '/api/v1/learning/', '/api/v1/annotations')):
            if self._internal_guard():
                return

        if self.path.startswith('/api/v1/harness/'):
            from backend.harness_service import HarnessTaskManager, generate_agent_summary
            manager = HarnessTaskManager()

            if self.path == '/api/v1/harness/status':
                self.send_response(200)
                self.send_header('Content-Type', 'application/json; charset=utf-8')
                self.end_headers()
                self.wfile.write(json.dumps(manager.get_status(), ensure_ascii=False).encode('utf-8'))
                return

            if self.path == '/api/v1/harness/agent-summary':
                self.send_response(200)
                self.send_header('Content-Type', 'application/json; charset=utf-8')
                self.end_headers()
                summary_text = generate_agent_summary()
                self.wfile.write(json.dumps({'agent_summary': summary_text}, ensure_ascii=False).encode('utf-8'))
                return

            if self.path.startswith('/api/v1/harness/case-summary'):
                from backend.harness_service import generate_single_case_summary
                query = parse_qs(urlparse(self.path).query)
                case_id = query.get('id', [''])[0]
                self.send_response(200)
                self.send_header('Content-Type', 'application/json; charset=utf-8')
                self.end_headers()
                res = generate_single_case_summary(case_id)
                self.wfile.write(json.dumps(res, ensure_ascii=False).encode('utf-8'))
                return

            if self.path == '/api/v1/harness/report':
                self.send_response(200)
                self.send_header('Content-Type', 'application/json; charset=utf-8')
                self.end_headers()
                rep_path = os.path.join(BASE_DIR, 'tests', 'harness_reports', 'latest_report.json')
                data = {}
                if os.path.exists(rep_path):
                    try:
                        with open(rep_path, 'r', encoding='utf-8') as f:
                            data = json.load(f)
                    except Exception:
                        pass
                self.wfile.write(json.dumps(data, ensure_ascii=False).encode('utf-8'))
                return

            if self.path == '/api/v1/harness/acceptance':
                self.send_response(200)
                self.send_header('Content-Type', 'application/json; charset=utf-8')
                self.end_headers()
                acc_path = os.path.join(BASE_DIR, 'tests', 'harness_reports', 'acceptance_report.json')
                data = {}
                if os.path.exists(acc_path):
                    try:
                        with open(acc_path, 'r', encoding='utf-8') as f:
                            data = json.load(f)
                    except Exception:
                        pass
                self.wfile.write(json.dumps(data, ensure_ascii=False).encode('utf-8'))
                return

            if self.path == '/api/v1/harness/cases':
                self.send_response(200)
                self.send_header('Content-Type', 'application/json; charset=utf-8')
                self.end_headers()
                from scripts.test_harness.runner import _get_hardcoded_cases, _discover_json_cases, _infer_tags
                cases = list(_get_hardcoded_cases())
                cases.extend(_discover_json_cases([
                    'tests/cases', 'tests/cases/generated', 'tests/cases/random',
                    'tests/cases/production', 'tests/cases/virtual']))
                case_items = []
                seen = set()
                for c in cases:
                    cid = c[2]
                    if cid in seen:
                        continue
                    seen.add(cid)
                    spec = c[0].get('usable', {})
                    case_items.append({
                        'case_id': cid,
                        'name': c[3],
                        'description': c[4],
                        'sku_count': len(c[1]),
                        'tags': _infer_tags(cid, c[4]),
                        'container': f"{spec.get('L',12):.1f}x{spec.get('W',2.4):.1f}x{spec.get('H',2.7):.1f}"
                    })
                self.wfile.write(json.dumps({'total': len(case_items), 'cases': case_items}, ensure_ascii=False).encode('utf-8'))
                return

        # 自学习状态（影子模式）：只读模型/数据摘要，不触发训练
        if self.path == '/api/v1/learning/status':
            payload_out = {'status': 'ok', 'model': {}, 'dataset': {}, 'train_report': {}}
            model_path = os.path.join(BASE_DIR, 'data', 'learning', 'policy_model.json')
            report_path = os.path.join(BASE_DIR, 'data', 'learning', 'train_report.json')
            summary_path = os.path.join(BASE_DIR, 'tests', 'harness_reports', 'learning_dataset_summary.json')
            for key, path in (('model', model_path), ('train_report', report_path),
                              ('dataset', summary_path)):
                if not os.path.exists(path):
                    continue
                try:
                    with open(path, 'r', encoding='utf-8') as f:
                        data = json.load(f)
                    if key == 'model':
                        payload_out[key] = {
                            'metrics': data.get('metrics') or {},
                            'k': data.get('k'),
                            'feature_names': data.get('feature_names') or [],
                            'sample_count': len(data.get('samples') or []),
                        }
                    else:
                        payload_out[key] = data
                except Exception as exc:
                    payload_out[key] = {'error': str(exc)}
            self.send_response(200)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.end_headers()
            self.wfile.write(json.dumps(payload_out, ensure_ascii=False).encode('utf-8'))
            return

        # 专家打标与方案评审 API: GET /api/v1/annotations
        if self.path.startswith('/api/v1/annotations'):
            parsed_query = parse_qs(urlparse(self.path).query)
            sol_id = parsed_query.get('solutionId', [None])[0]
            rating = parsed_query.get('rating', [None])[0]
            items = get_annotations(filter_solution_id=sol_id, filter_rating=rating)
            self.send_response(200)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.end_headers()
            self.wfile.write(json.dumps({'status': 'ok', 'total': len(items), 'annotations': items}, ensure_ascii=False).encode('utf-8'))
            return

        # 渐进式推演进度（轮询）
        if path_only.startswith('/api/v1/loading/') and path_only.endswith('/progress'):
            _parts = [p for p in path_only.split('/') if p]
            _job_id = _parts[3] if len(_parts) >= 4 else ''
            _q = parse_qs(parsed_url.query)
            try:
                _cursor = int((_q.get('cursor') or ['0'])[0])
            except (TypeError, ValueError):
                _cursor = 0
            self._send_json(200, {
                'success': True,
                'jobId': _job_id,
                **DEFAULT_LOADING_API.get_progress(_job_id, _cursor),
            })
            return

        loading_response = DEFAULT_LOADING_API.dispatch(self.path)
        if loading_response is not None:
            status, payload = loading_response
            self.send_response(status)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.end_headers()
            self.wfile.write(json.dumps(payload, ensure_ascii=False).encode('utf-8'))
            return

        # Serve static files for all other GET paths (allowlist only)
        parsed_get = urlparse(self.path)
        if parsed_get.path == '/design-system.html':
            target = '/frontend/design-system.html' + (('?' + parsed_get.query) if parsed_get.query else '')
            self.send_response(302)
            self.send_header('Location', target)
            self.end_headers()
            return
        if not is_allowed_static_path(self.path, BASE_DIR):
            self.send_error(404, "Not Found")
            return
        super().do_GET()

    def do_POST(self):
        if not self._request_authorized():
            self._reject_unauthorized()
            return

        parsed_url = urlparse(self.path)
        path_only = parsed_url.path
        locale = self._req_locale()

        # 用户货单库（需登录）：保存当前货单 / 删除已保存货单
        if path_only == '/api/v1/manifests' or path_only.startswith('/api/v1/manifests/'):
            user, err = authenticate_request(self.headers, SAAS_STORE)
            if err or not user:
                self._saas_error(401, err or 'AUTH_REQUIRED', locale)
                return
            try:
                tail = path_only[len('/api/v1/manifests'):].strip('/')
                if tail.endswith('/delete'):
                    target_id = tail[:-len('/delete')].strip('/')
                    if not target_id or not MANIFEST_STORE.delete(user['id'], target_id):
                        self._saas_error(404, 'MANIFEST_NOT_FOUND', self._req_locale(user))
                        return
                    self._send_json(200, {'success': True, 'deleted': target_id})
                    return
                if tail:
                    self._send_json(404, {'success': False, 'code': 'NOT_FOUND', 'error': '接口不存在'})
                    return
                body = self._read_json_body()
                record = MANIFEST_STORE.create(
                    user['id'],
                    name=body.get('name'),
                    items=body.get('items'),
                    container_type=body.get('container_type'),
                    overwrite_id=str(body.get('id') or '').strip(),
                )
                self._send_json(201, {'success': True, 'manifest': {
                    k: v for k, v in record.items() if k != 'items'
                }, 'sku_count': record.get('sku_count', 0)})
            except ValueError as exc:
                raw = str(exc)
                mapping = {
                    'NOT_FOUND': ('MANIFEST_NOT_FOUND', 404, {}),
                    'EMPTY_ITEMS': ('MANIFEST_EMPTY', 400, {}),
                    'INVALID_ITEMS': ('MANIFEST_INVALID', 400, {}),
                    'PAYLOAD_TOO_LARGE': ('MANIFEST_TOO_LARGE', 413, {}),
                    'QUOTA_EXCEEDED': ('MANIFEST_LIMIT_EXCEEDED', 409, {'limit': 50}),
                }
                code, status, extra = mapping.get(raw, ('INVALID_INPUT', 400, {}))
                self._saas_error(status, code, self._req_locale(user), **extra)
            except Exception as exc:
                self._saas_error(400, 'INVALID_INPUT', self._req_locale(user), detail=str(exc))
            return

        # SaaS 商业网关 POST 路由：注册、登录、下单、支付回调、只读分享
        if path_only == '/api/v1/auth/register':
            try:
                body = self._read_json_body()
                email = str(body.get('email') or '').strip()
                password = str(body.get('password') or '')
                if not email or '@' not in email or len(password) < 6:
                    self._saas_error(400, 'INVALID_INPUT', locale)
                    return
                region = str(body.get('region') or 'cn').strip().upper()
                loc = normalize_locale(body.get('locale') or ('zh-CN' if region == 'CN' else 'en-US'))
                unit = str(body.get('unit_system') or 'metric').strip().lower()
                if unit not in ('metric', 'imperial'):
                    unit = 'metric'
                user = SAAS_STORE.create_user(
                    email=email, password_hash=hash_password(password),
                    region=region, locale=loc, unit_system=unit,
                )
                token = create_jwt({'sub': user['id'], 'email': user['email']})
                self._send_json(201, {
                    'success': True, 'token': token,
                    'user': _safe_user(user),
                    'quota': SAAS_STORE.get_quota_summary(user['id']),
                })
            except ValueError as exc:
                code = str(exc) if str(exc) == 'EMAIL_EXISTS' else 'INVALID_INPUT'
                self._saas_error(409 if code == 'EMAIL_EXISTS' else 400, code, locale)
            except Exception as exc:
                self._saas_error(400, 'INVALID_INPUT', locale, detail=str(exc))
            return

        if path_only == '/api/v1/auth/login':
            try:
                body = self._read_json_body()
                email = str(body.get('email') or '').strip()
                password = str(body.get('password') or '')
                user = SAAS_STORE.get_user_by_email(email) if email else None
                if not user or not verify_password(password, user.get('password_hash', '')):
                    self._saas_error(401, 'INVALID_CREDENTIALS', locale)
                    return
                token = create_jwt({'sub': user['id'], 'email': user['email']})
                self._send_json(200, {
                    'success': True, 'token': token,
                    'user': _safe_user(user),
                    'quota': SAAS_STORE.get_quota_summary(user['id']),
                })
            except Exception as exc:
                self._saas_error(400, 'INVALID_INPUT', locale, detail=str(exc))
            return

        if path_only == '/api/v1/billing/checkout':
            user, err = authenticate_request(self.headers, SAAS_STORE)
            if err or not user:
                self._saas_error(401, err or 'AUTH_REQUIRED', locale)
                return
            locale = self._req_locale(user)
            try:
                body = self._read_json_body()
                provider = str(body.get('provider') or '').strip().lower()
                if provider not in ('wechat', 'alipay', 'stripe', 'paddle'):
                    self._saas_error(400, 'INVALID_PROVIDER', locale)
                    return
                item_type = str(body.get('item_type') or '').strip().lower()
                item_id = str(body.get('item_id') or '').strip()
                # 兼容早期前端 {plan_id} 载荷：缺省 item_id 时按套餐下单
                if not item_id and body.get('plan_id'):
                    item_id = str(body.get('plan_id')).strip()
                    item_type = 'plan'
                if not item_type:
                    item_type = 'credit_pack' if item_id.startswith('pack_') else 'plan'
                currency = str(body.get('currency') or ('CNY' if provider in ('wechat', 'alipay') else 'USD')).upper()
                order = SAAS_STORE.create_order(user['id'], item_type, item_id, currency, provider)
                return_url = str(body.get('return_url') or '').strip()
                session = PAYMENT_GATEWAY.create_checkout_session(order, user, return_url=return_url)
                self._send_json(200, {
                    'success': True,
                    **session,
                })
            except ValueError as exc:
                self._saas_error(400, str(exc), locale)
            except Exception as exc:
                self._saas_error(400, 'INVALID_INPUT', locale, detail=str(exc))
            return

        if path_only.startswith('/api/v1/billing/webhook/'):
            provider = path_only[len('/api/v1/billing/webhook/'):].strip('/').lower()
            try:
                raw_body = self._read_raw_body()
                query = parse_qs(parsed_url.query)
                headers_dict = {k: v for k, v in self.headers.items()}
                verify_res = PAYMENT_GATEWAY.verify_webhook(provider, raw_body, headers_dict, query)
                if not verify_res.ok:
                    status_code = 403 if verify_res.reason in (
                        'SANDBOX_DISABLED', 'SIGNATURE_MISMATCH', 'INVALID_SIGNATURE_HEADER',
                        'TIMESTAMP_EXPIRED', 'MISSING_SECRET'
                    ) else 400
                    self._saas_error(status_code, verify_res.reason or 'WEBHOOK_VERIFICATION_FAILED', locale)
                    return
                order_id = verify_res.order_id
                if not order_id:
                    self._saas_error(404, 'ORDER_NOT_FOUND', locale)
                    return
                is_first = WEBHOOK_GUARD.check_and_mark(provider, verify_res.event_id, order_id)
                order = SAAS_STORE.mark_order_paid(
                    order_id,
                    provider_ref=verify_res.provider_ref or f"{verify_res.mode}_{provider}_{int(time.time())}",
                )
                if not order:
                    self._saas_error(404, 'ORDER_NOT_FOUND', locale)
                    return
                if is_first and (verify_res.mode == 'live' or verify_res.amount is not None):
                    amt_ok, amt_reason = PAYMENT_GATEWAY.validate_order_amount(
                        order, verify_res.amount, verify_res.currency
                    )
                    if not amt_ok:
                        self._saas_error(400, amt_reason, locale)
                        return
                self._send_json(200, {
                    'success': True,
                    'idempotent_replay': not is_first,
                    'provider': provider,
                    'mode': verify_res.mode,
                    'order': order,
                    'quota': SAAS_STORE.get_quota_summary(order['user_id']),
                })
            except Exception as exc:
                self._saas_error(400, 'INVALID_INPUT', locale, detail=str(exc))
            return

        if path_only in ('/api/v1/export/excel', '/api/v1/export/pdf'):
            if _saas_mode_enabled() or _has_saas_auth_header(self.headers):
                user, err = authenticate_request(self.headers, SAAS_STORE)
                if err or not user:
                    self._saas_error(401, err or 'AUTH_REQUIRED', locale)
                    return
                locale = self._req_locale(user)
                plan = get_plan(user['plan_id']) or {}
                if not plan.get('allow_export', False):
                    self._saas_error(403, 'PRO_FEATURE_REQUIRED', locale)
                    return
            try:
                body = self._read_json_body(max_bytes=12 * 1024 * 1024)
                req_locale = normalize_locale(body.get('locale') or locale)
                export_opts = normalize_options(body.get('export_options'))
                c_spec = body.get('container') or body.get('containerSpec') or {}
                code = str(c_spec.get('code') or 'container').replace(' ', '_')
                if path_only.endswith('/excel'):
                    content = build_loading_excel(body, locale=req_locale, options=export_opts)
                    self._send_bytes(
                        200,
                        content,
                        'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                        filename=f'loading-report-{code}.xlsx',
                    )
                else:
                    content = build_loading_pdf(body, locale=req_locale, options=export_opts)
                    self._send_bytes(
                        200,
                        content,
                        'application/pdf',
                        filename=f'loading-report-{code}.pdf',
                    )
            except Exception as exc:
                self._saas_error(400, 'INVALID_INPUT', locale, detail=str(exc))
            return

        if path_only == '/api/v1/share':
            user, err = authenticate_request(self.headers, SAAS_STORE)
            if err or not user:
                self._saas_error(401, err or 'AUTH_REQUIRED', locale)
                return
            locale = self._req_locale(user)
            plan = get_plan(user['plan_id']) or {}
            if not plan.get('allow_share_link', False):
                self._saas_error(403, 'PRO_FEATURE_REQUIRED', locale)
                return
            try:
                body = self._read_json_body(max_bytes=10 * 1024 * 1024)
                job_id = str(body.get('job_id') or body.get('solutionId') or f"sol_{int(time.time())}")
                payload_data = body.get('payload') if 'payload' in body else body
                link = SAAS_STORE.create_share_link(user['id'], job_id, payload_data)
                self._send_json(200, {
                    'success': True, **link,
                    'share_url': f"/api/v1/share/{link['token']}",
                })
            except Exception as exc:
                self._saas_error(400, 'INVALID_INPUT', locale, detail=str(exc))
            return
        # P3 编辑建议：规则候选 + 独立验证器过滤
        if path_only == '/api/v1/feedback/suggest-edits':
            if self._internal_guard():
                return
            try:
                body = self._read_json_body(max_bytes=MAX_BODY_BYTES)
            except ValueError as exc:
                too_large = str(exc) == 'PAYLOAD_TOO_LARGE'
                self._send_json(413 if too_large else 400, {
                    'success': False, 'code': 'EDIT_INPUT_INVALID',
                    'error': '请求体过大' if too_large else str(exc),
                })
                return
            _edit_ranker = None
            _ranker_path = (os.environ.get('AICIVS_EDIT_RANKER') or '').strip()
            if _ranker_path:
                try:
                    from backend.feedback.edit_ranker import load_edit_ranker
                    _model_path = (os.path.join(BASE_DIR, 'data', 'models', 'edit_ranker.json')
                                   if _ranker_path == '1' else _ranker_path)
                    _edit_ranker = load_edit_ranker(_model_path)
                except Exception:
                    _edit_ranker = None
            _suggest_ctx = body.get('context') or {}
            if not _suggest_ctx:
                _cargo = body.get('cargo') or []
                _suggest_ctx = {
                    'manifestSkuCount': len(_cargo),
                    'manifestTotalCbm': round(sum(
                        float(c.get('w', 0)) * float(c.get('d', 0)) * float(c.get('h', 0)) * float(c.get('quantity', 0))
                        for c in _cargo), 3),
                }
            result = suggest_edits(
                body.get('container') or {}, body.get('cargo') or [],
                body.get('placements') or [], str(body.get('boxId') or body.get('box_id') or ''),
                step=float(body.get('step') or 0.05), ranker=_edit_ranker,
                context=_suggest_ctx,
            )
            self._send_json(200, {'success': True, **result})
            return

        # P2 编辑会话：记录自动方案 → 人工最终方案结果
        if path_only == '/api/v1/feedback/edit-session':
            if self._internal_guard():
                return
            try:
                body = self._read_json_body(max_bytes=MAX_BODY_BYTES)
            except ValueError as exc:
                too_large = str(exc) == 'PAYLOAD_TOO_LARGE'
                self._send_json(413 if too_large else 400, {
                    'success': False, 'code': 'EDIT_INPUT_INVALID',
                    'error': '请求体过大' if too_large else str(exc),
                })
                return
            validation = validate_layout(
                body.get('container') or {}, body.get('cargo') or [],
                body.get('placements') or [], include_cavity=True,
            )
            session = EDIT_STORE.add_edit_session(body, validation)
            self._send_json(200 if validation.get('valid') else 422, {
                'success': bool(validation.get('valid')),
                'validation': validation, 'session': session,
            })
            return

        # P0 采用反馈：用户采用某个候选方案
        if path_only == '/api/v1/feedback/plan-adoption':
            if self._internal_guard():
                return
            try:
                body = self._read_json_body(max_bytes=MAX_BODY_BYTES)
                adoption = EDIT_STORE.add_plan_feedback(body)
                self._send_json(200, {'success': True, 'adoption': adoption})
            except ValueError as exc:
                self._send_json(422, {'success': False, 'code': str(exc), 'error': '缺少 chosenPlanKey'})
            except Exception as exc:
                self._send_json(400, {'success': False, 'code': 'INVALID_INPUT', 'error': str(exc)})
            return

        # P2 人工编辑：校验 + 记录
        if path_only in ('/api/v1/feedback/validate', '/api/v1/feedback/edits'):
            if self._internal_guard():
                return
            try:
                body = self._read_json_body(max_bytes=MAX_BODY_BYTES)
            except ValueError as exc:
                too_large = str(exc) == 'PAYLOAD_TOO_LARGE'
                self._send_json(413 if too_large else 400, {
                    'success': False, 'code': 'EDIT_INPUT_INVALID',
                    'error': '请求体过大' if too_large else str(exc),
                })
                return
            validation = validate_layout(
                body.get('container') or {},
                body.get('cargo') or [],
                body.get('placements') or [],
                include_cavity=(path_only != '/api/v1/feedback/validate'),
            )
            if path_only == '/api/v1/feedback/validate':
                self._send_json(200, {'success': True, 'validation': validation})
                return
            accepted = bool(validation.get('valid'))
            event = EDIT_STORE.add_event(body, validation)
            self._send_json(200 if accepted else 422, {
                'success': accepted, 'accepted': accepted,
                'validation': validation, 'event': event,
            })
            return

        # 内部工具 POST：测试触发 / 中断、专家标注（SaaS 下仅管理员）
        if path_only.startswith(('/api/v1/harness/', '/api/v1/annotations')):
            if self._internal_guard():
                return

        # 专家打标与方案评审 API: POST /api/v1/annotations
        if self.path == '/api/v1/annotations':
            content_length = int(self.headers.get('Content-Length', 0))
            body = self.rfile.read(content_length)
            try:
                data = json.loads(body.decode('utf-8')) if body else {}
                saved = save_annotation(data)
                self.send_response(200)
                self.send_header('Content-Type', 'application/json; charset=utf-8')
                self.end_headers()
                self.wfile.write(json.dumps({'status': 'ok', 'annotation': saved}, ensure_ascii=False).encode('utf-8'))
            except Exception as e:
                self.send_response(400)
                self.send_header('Content-Type', 'application/json; charset=utf-8')
                self.end_headers()
                self.wfile.write(json.dumps({'status': 'error', 'message': str(e)}, ensure_ascii=False).encode('utf-8'))
            return

        # 测试平台专用 POST API 路由
        if self.path.startswith('/api/v1/harness/'):
            from backend.harness_service import HarnessTaskManager
            manager = HarnessTaskManager()

            content_length = int(self.headers.get('Content-Length', 0))
            body = self.rfile.read(content_length) if content_length > 0 else b'{}'
            payload = {}
            if body:
                try:
                    payload = json.loads(body.decode('utf-8'))
                except Exception:
                    pass

            if self.path == '/api/v1/harness/run':
                res = manager.start_test(payload)
                self.send_response(200)
                self.send_header('Content-Type', 'application/json; charset=utf-8')
                self.end_headers()
                self.wfile.write(json.dumps(res, ensure_ascii=False).encode('utf-8'))
                return

            if self.path == '/api/v1/harness/stop':
                res = manager.stop_test()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json; charset=utf-8')
                self.end_headers()
                self.wfile.write(json.dumps({'stopped': res}, ensure_ascii=False).encode('utf-8'))
                return

        # 运营后台（/api/v1/admin/*）
        if path_only.startswith('/api/v1/admin/'):
            handle_admin_request(self, 'POST', path_only, parse_qs(parsed_url.query), SAAS_STORE)
            return

        # 前台用户中心（/api/v1/account/*）
        if path_only.startswith('/api/v1/account/'):
            handle_account_request(self, 'POST', path_only, parse_qs(parsed_url.query), SAAS_STORE)
            return

        # 订单级多柜规划：提交（异步）与取消
        if path_only == '/api/v1/orders/plan':
            try:
                body = self._read_json_body(max_bytes=MAX_BODY_BYTES)
            except ValueError as exc:
                too_large = str(exc) == 'PAYLOAD_TOO_LARGE'
                self._send_json(413 if too_large else 400, {
                    'success': False,
                    'code': 'PAYLOAD_TOO_LARGE' if too_large else 'ORDER_INPUT_INVALID',
                    'error': '请求体过大' if too_large else str(exc),
                })
                return
            try:
                order_request = parse_order_payload(body)
            except ValueError as exc:
                self._send_json(422, {
                    'success': False, 'code': 'ORDER_INPUT_INVALID', 'error': str(exc),
                })
                return
            _order_user_id = None
            if _saas_mode_enabled() or _has_saas_auth_header(self.headers):
                _order_user, _auth_err = authenticate_request(self.headers, SAAS_STORE)
                if _auth_err or not _order_user:
                    self._saas_error(401, _auth_err or 'AUTH_REQUIRED', self._req_locale())
                    return
                _ok, _q_err, _q_info = SAAS_STORE.check_and_consume_solve(
                    _order_user['id'],
                    sku_count=len(order_request.cargo_list),
                    algorithm_mode='order',
                )
                if not _ok:
                    _status = 402 if _q_err == 'QUOTA_EXCEEDED' else 403
                    self._saas_error(_status, _q_err or 'QUOTA_EXCEEDED',
                                     self._req_locale(_order_user))
                    return
                _order_user_id = _order_user['id']
            try:
                record = ORDER_PLAN_SERVICE.submit(
                    order_request,
                    order_id=body.get('orderId'),
                    user_id=_order_user_id,
                )
            except ValueError as exc:
                self._send_json(422, {
                    'success': False, 'code': 'ORDER_INPUT_INVALID', 'error': str(exc),
                })
                return
            _resp_status = 202 if record.get('status') in ('queued', 'running') else 200
            self._send_json(_resp_status, {
                'success': True,
                'orderId': record.get('orderId'),
                'status': record.get('status'),
                'stage': record.get('stage'),
                'statusUrl': f"/api/v1/orders/{record.get('orderId')}",
            })
            return

        if path_only.startswith('/api/v1/orders/') and path_only.endswith('/cancel'):
            if _saas_mode_enabled() or _has_saas_auth_header(self.headers):
                _order_user, _auth_err = authenticate_request(self.headers, SAAS_STORE)
                if _auth_err or not _order_user:
                    self._saas_error(401, _auth_err or 'AUTH_REQUIRED', self._req_locale())
                    return
            _order_id = path_only[len('/api/v1/orders/'):-len('/cancel')].strip('/')
            if not _order_id or '/' in _order_id:
                self._send_json(404, {'success': False, 'code': 'ORDER_NOT_FOUND',
                                      'error': '订单不存在'})
                return
            _record = ORDER_PLAN_SERVICE.cancel(_order_id)
            if not _record:
                self._send_json(404, {'success': False, 'code': 'ORDER_NOT_FOUND',
                                      'error': '订单不存在'})
                return
            self._send_json(200, {'success': True, **_record})
            return

        if self.path == '/api/v1/manifest/parse':
            import base64
            if _saas_mode_enabled() or _has_saas_auth_header(self.headers):
                _u, _err = authenticate_request(self.headers, SAAS_STORE)
                if _err or not _u:
                    self._saas_error(401, _err or 'AUTH_REQUIRED', self._req_locale())
                    return
                _plan = get_plan(_u['plan_id']) or {}
                if not _plan.get('allow_dirty_import', False):
                    self._saas_error(403, 'PRO_FEATURE_REQUIRED', self._req_locale(_u))
                    return
            try:
                content_length = int(self.headers.get('Content-Length', 0) or 0)
                if content_length <= 0 or content_length > 20 * 1024 * 1024:
                    self.send_response(400)
                    self.send_header('Content-Type', 'application/json; charset=utf-8')
                    self.end_headers()
                    self.wfile.write(json.dumps({'status': 'error', 'message': '无效的请求体大小'}, ensure_ascii=False).encode('utf-8'))
                    return
                body = self.rfile.read(content_length)
                data = json.loads(body.decode('utf-8')) if body else {}
                b64 = data.get('content_base64', '')
                if ',' in b64 and b64.startswith('data:'):
                    b64 = b64.split(',', 1)[1]
                raw_bytes = base64.b64decode(b64)
                from backend.importer import parse_manifest_bytes
                res = parse_manifest_bytes(
                    raw_bytes=raw_bytes,
                    filename=data.get('filename', 'manifest.xlsx'),
                    container_type=data.get('container_type', '40HQ'),
                    sheet_name=data.get('sheet_name'),
                    override_mapping=data.get('override_mapping'),
                    override_units=data.get('override_units'),
                )
                self.send_response(200)
                self.send_header('Content-Type', 'application/json; charset=utf-8')
                self.end_headers()
                self.wfile.write(json.dumps(res, ensure_ascii=False).encode('utf-8'))
            except Exception as e:
                self.send_response(400)
                self.send_header('Content-Type', 'application/json; charset=utf-8')
                self.end_headers()
                self.wfile.write(json.dumps({'status': 'error', 'message': f'货单解析失败: {e}'}, ensure_ascii=False).encode('utf-8'))
            return

        # 只读规则冲突预检：接收 {"manifest": [...], "container": {...}}，不触发求解
        if path_only == '/api/v1/loading/precheck-rules':
            try:
                body = self._read_json_body(max_bytes=MAX_BODY_BYTES)
            except ValueError as exc:
                too_large = str(exc) == 'PAYLOAD_TOO_LARGE'
                self._send_json(413 if too_large else 400, {
                    'success': False,
                    'code': 'PAYLOAD_TOO_LARGE' if too_large else 'INPUT_INVALID',
                    'error': '请求体过大' if too_large else str(exc),
                })
                return
            except Exception as exc:
                self._send_json(400, {'success': False, 'code': 'INPUT_INVALID', 'error': str(exc)})
                return
            manifest = body.get('manifest') if 'manifest' in body else (body.get('cargo') or body.get('sku') or [])
            if not isinstance(manifest, list):
                self._send_json(400, {
                    'success': False, 'code': 'INPUT_INVALID', 'error': 'manifest 必须为数组',
                })
                return
            from backend.solver_v2.api.rule_conflict_inspector import inspect_manifest_rule_conflicts
            report = inspect_manifest_rule_conflicts(
                manifest, container=body.get('container') or body.get('containerSpec'),
            )
            self._send_json(200, {'success': True, **report})
            return

        # 商业化标准异步求解接口：支持 Idempotency-Key 去重，立即返回 202 Accepted
        if path_only == '/api/v1/jobs':
            try:
                body = self._read_json_body(max_bytes=MAX_BODY_BYTES)
            except ValueError as exc:
                too_large = str(exc) == 'PAYLOAD_TOO_LARGE'
                self._send_json(413 if too_large else 400, {
                    'success': False,
                    'code': 'PAYLOAD_TOO_LARGE' if too_large else 'INPUT_INVALID',
                    'error': '请求体过大' if too_large else str(exc),
                })
                return
            except Exception as exc:
                self._send_json(400, {'success': False, 'code': 'INPUT_INVALID', 'error': str(exc)})
                return
            try:
                ctx = parse_pack_request(
                    body, self.headers,
                    apply_tolerance_fn=_apply_industrial_tolerance_preset,
                    parse_pallet_fn=_parse_pallet_params,
                    saas_enabled=_saas_mode_enabled(),
                    has_saas_header=_has_saas_auth_header(self.headers),
                    saas_store=SAAS_STORE,
                    req_locale_fn=self._req_locale,
                )
                resp = submit_async_pack(
                    ctx, solve_queue=SOLVE_QUEUE, loading_api=DEFAULT_LOADING_API,
                    idempotency_key=self.headers.get('Idempotency-Key'), progressive=False,
                )
                self._send_json(202, resp)
                return
            except PackPipelineError as exc:
                if exc.saas_error:
                    self._saas_error(exc.status_code, exc.code, exc.locale or self._req_locale())
                else:
                    self._send_json(exc.status_code, {
                        'success': False, 'code': exc.code, 'error': str(exc), **exc.extra_body,
                    }, extra_headers=exc.extra_headers or None)
                return
            except Exception as exc:
                status, err_data = classify_api_exception(exc)
                self._send_json(status, err_data)
                return

        # 渐进式推演：后台 job，立即返回 job_id；进度走 /loading/{id}/progress。
        if (path_only == '/api/v1/loading/jobs/progressive'
                and os.environ.get('AICIVS_PROGRESSIVE_EXPERIMENT') == '1'):
            try:
                body = self._read_json_body(max_bytes=MAX_BODY_BYTES)
            except ValueError as exc:
                too_large = str(exc) == 'PAYLOAD_TOO_LARGE'
                self._send_json(413 if too_large else 400, {
                    'success': False, 'code': 'INPUT_INVALID',
                    'error': '请求体过大' if too_large else str(exc),
                })
                return
            try:
                ctx = parse_pack_request(
                    body, self.headers,
                    apply_tolerance_fn=_apply_industrial_tolerance_preset,
                    parse_pallet_fn=_parse_pallet_params,
                    saas_enabled=_saas_mode_enabled(),
                    has_saas_header=_has_saas_auth_header(self.headers),
                    saas_store=SAAS_STORE,
                    req_locale_fn=self._req_locale,
                )
                resp = submit_async_pack(
                    ctx, solve_queue=SOLVE_QUEUE, loading_api=DEFAULT_LOADING_API,
                    idempotency_key=self.headers.get('Idempotency-Key'), progressive=True,
                )
                self._send_json(200, resp)
                return
            except PackPipelineError as exc:
                if exc.saas_error:
                    self._saas_error(exc.status_code, exc.code, exc.locale or self._req_locale())
                else:
                    self._send_json(exc.status_code, {
                        'success': False, 'code': exc.code, 'error': str(exc), **exc.extra_body,
                    }, extra_headers=exc.extra_headers or None)
                return
            except Exception as exc:
                self._send_json(400, {'success': False, 'code': 'INPUT_INVALID', 'error': str(exc)})
                return

        if self.path in ('/api/v1/pack', '/api/v2/pack', '/api/v1/loading/jobs'):
            try:
                content_length = int(self.headers.get('Content-Length', 0) or 0)
            except (TypeError, ValueError):
                content_length = -1
            if content_length < 0:
                self.send_response(400)
                self.send_header('Content-Type', 'application/json; charset=utf-8')
                self.end_headers()
                self.wfile.write(json.dumps({
                    'success': False, 'code': 'INPUT_INVALID',
                    'error': 'Content-Length 非法', 'category': 'INPUT_INVALID',
                    'retryable': False}, ensure_ascii=False).encode('utf-8'))
                return
            if content_length > MAX_BODY_BYTES:
                self.send_response(413)
                self.send_header('Content-Type', 'application/json; charset=utf-8')
                self.end_headers()
                self.wfile.write(json.dumps({
                    'success': False, 'code': 'PAYLOAD_TOO_LARGE',
                    'error': f'请求体 {content_length} 字节超过上限 {MAX_BODY_BYTES}',
                    'category': 'INPUT_INVALID', 'retryable': False},
                    ensure_ascii=False).encode('utf-8'))
                return
            body = self.rfile.read(content_length)

            try:
                payload = json.loads(body.decode('utf-8')) if body else {}
                solver_version = str(payload.get('solverVersion', '')).lower()

                # V2 route or requested solverVersion == 'v2'
                is_job_endpoint = self.path == '/api/v1/loading/jobs'
                is_v2_endpoint = is_job_endpoint or self.path == '/api/v2/pack' or solver_version.startswith('v2')

                if is_v2_endpoint:
                    try:
                        ctx = parse_pack_request(
                            payload, self.headers,
                            apply_tolerance_fn=_apply_industrial_tolerance_preset,
                            parse_pallet_fn=_parse_pallet_params,
                            saas_enabled=_saas_mode_enabled(),
                            has_saas_header=_has_saas_auth_header(self.headers),
                            saas_store=SAAS_STORE,
                            req_locale_fn=self._req_locale,
                            with_learning=True,
                        )
                        result = run_sync_pack(
                            ctx,
                            is_job_endpoint=is_job_endpoint,
                            solve_queue=SOLVE_QUEUE,
                            solve_gate=SOLVE_GATE,
                            loading_api=DEFAULT_LOADING_API,
                            idempotency_key=self.headers.get('Idempotency-Key'),
                            shadow_ranker_fn=_shadow_plan_ranker,
                        )
                    except PackPipelineError as exc:
                        if exc.saas_error:
                            self._saas_error(exc.status_code, exc.code, exc.locale or self._req_locale())
                        else:
                            self._send_json(exc.status_code, {
                                'success': False, 'code': exc.code, 'error': str(exc), **exc.extra_body,
                            }, extra_headers=exc.extra_headers or None)
                        return

                    print(f"[PACK-V2] Result: placed={result.get('totalCount',0)}, util={result.get('utilization',0)}%, elapsed={result.get('elapsedMs',0)}ms")

                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json; charset=utf-8')
                    self.send_header('X-Solver-Version', 'v2.0.0')
                    self.end_headers()
                    self.wfile.write(json.dumps(result, ensure_ascii=False).encode('utf-8'))
                    return

                # Fallback to Legacy v1.x packer for backward compatibility (disabled by default)
                if os.environ.get('AICIVS_ALLOW_LEGACY_V1', '').strip() != '1':
                    self._send_json(400, {
                        'success': False,
                        'code': 'LEGACY_V1_DISABLED',
                        'error': 'Legacy V1 /api/v1/pack 已默认禁用，请传入 solverVersion="v2" 或使用 /api/v2/pack（开发环境可设 AICIVS_ALLOW_LEGACY_V1=1）',
                    })
                    return
                container_spec = payload.get('containerSpec', {})
                manifest = payload.get('manifest', [])
                weights = payload.get('weights', None)
                gap = float(payload.get('gap', 0) or 0)
                strategy = payload.get('strategy', 'cluster')
                enable_cog = bool(payload.get('enableCoGBalance', True))
                use_plan = bool(payload.get('usePlan', True))

                sku_summary = ', '.join([f"{m.get('sku','?')}({m.get('requirement','?')})" for m in manifest[:5]])
                print(f"[PACK-V1] Received: {len(manifest)} SKUs, weights={weights is not None}, specs={container_spec.get('code','?')}")
                print(f"[PACK-V1] SKUs: {sku_summary}{'...' if len(manifest) > 5 else ''}")
                print(f"[PACK-V1] Params: strategy={strategy}, gap={gap}m, enableCoGBalance={enable_cog}")

                packer = IndustrialSmartContainerPacker(container_spec, weights,
                                                        gap=gap, strategy=strategy,
                                                        enableCoGBalance=enable_cog,
                                                        usePlan=use_plan)
                result = packer.pack(manifest)

                print(f"[PACK-V1] Result: placed={result.get('totalCount',0)}, util={result.get('utilization',0)}%, elapsed={result.get('elapsedMs',0)}ms")

                self.send_response(200)
                self.send_header('Content-Type', 'application/json; charset=utf-8')
                self.end_headers()
                self.wfile.write(json.dumps(result, ensure_ascii=False).encode('utf-8'))
            except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError):
                pass
            except Exception as e:
                status, err_data = classify_api_exception(e)
                if status >= 500:
                    traceback.print_exc()
                    err_data['traceback'] = traceback.format_exc()
                else:
                    print(f"[PACK-V2-INPUT] {err_data['code']}: {err_data['error']}")
                try:
                    self.send_response(status)
                    self.send_header('Content-Type', 'application/json; charset=utf-8')
                    self.end_headers()
                    self.wfile.write(json.dumps(err_data).encode('utf-8'))
                except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError):
                    pass
            return

        # 消费未读完的 POST 请求体后再返回 404 JSON，避免 Safari 等浏览器因 TCP RST 报 Load failed 无法触发回退
        try:
            _unread_len = int(self.headers.get('Content-Length') or 0)
            if 0 < _unread_len <= MAX_BODY_BYTES:
                self.rfile.read(_unread_len)
        except Exception:
            pass
        self._send_json(404, {'success': False, 'code': 'NOT_FOUND', 'error': 'Not Found'})

    def log_message(self, format, *args):
        """Override to add timestamp prefix."""
        sys.stderr.write(f"[{time.strftime('%H:%M:%S')}] {format % args}\n")

def run_server(port=8080, host="127.0.0.1"):
    if sys.platform == 'win32':
        try:
            sys.stdout.reconfigure(encoding='utf-8')
            sys.stderr.reconfigure(encoding='utf-8')
        except Exception:
            pass

    server_address = (host, port)
    httpd = ThreadedHTTPServer(server_address, AICIVSRequestHandler)
    print(f"=================================================================")
    print(f"  3D-AICIVS Python 3 Microservice Server running on {host}:{port}")
    if host not in ("127.0.0.1", "localhost", "::1"):
        print(f"  ⚠️  监听非本机地址 {host}：请确认已配置 AICIVS_API_TOKEN / 反向代理")
    print(f"  REST API Endpoints:")
    print(f"    - V2 API: http://localhost:{port}/api/v2/pack")
    print(f"    - V1 API: http://localhost:{port}/api/v1/pack")
    print(f"  Web UI Application: http://localhost:{port}/")
    print(f"=================================================================")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nServer shutting down gracefully.")
        httpd.server_close()

if __name__ == '__main__':
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8080
    host = sys.argv[2] if len(sys.argv) > 2 else os.environ.get('AICIVS_HOST', '').strip()
    if not host:
        host = '0.0.0.0' if os.environ.get('AICIVS_ALLOW_LAN', '') == '1' else '127.0.0.1'
    run_server(port, host)
