(function (root, factory) {
  const api = factory(root);
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.BLK007D = api;
})(typeof window !== 'undefined' ? window : globalThis, function (root) {
  'use strict';

  const CalculationMode = Object.freeze({ BACKEND: 'BACKEND', MOCK: 'MOCK' });
  const BackendStatus = Object.freeze({ ONLINE: 'ONLINE', OFFLINE: 'OFFLINE', CHECKING: 'CHECKING' });
  // The current production pipeline performs the complete wall, recomposition,
  // Top Fill and GlobalValidator pass before POST /loading/jobs returns.  The
  // 14-SKU benchmark normally exceeds two minutes, so the transport timeout
  // must not be shorter than a valid solver run.
  const LOADING_JOB_TIMEOUT_MS = 300000;
  const ErrorType = Object.freeze({
    NETWORK_ERROR: 'NETWORK_ERROR', TIMEOUT: 'TIMEOUT', SERVER_ERROR: 'SERVER_ERROR',
    INVALID_RESULT: 'INVALID_RESULT', SCHEMA_ERROR: 'SCHEMA_ERROR',
    INPUT_CONSTRAINT: 'INPUT_CONSTRAINT',
    AUTH_REQUIRED: 'AUTH_REQUIRED'
  });

  class BackendError extends Error {
    constructor(type, message, status, details) {
      super(message);
      this.name = 'BackendError';
      this.type = type;
      this.status = status;
      this.details = details || null;
      if (details && details.traceback) this.stack = `${this.stack || message}\nBackend traceback:\n${details.traceback}`;
    }
  }

  function getMode(search) {
    const query = new URLSearchParams(search === undefined ? (root.location ? root.location.search : '') : search);
    return query.get('mode') === 'mock' ? CalculationMode.MOCK : CalculationMode.BACKEND;
  }

  function configuredBase() {
    if (root.__VITE_LOADING_API_URL__) return String(root.__VITE_LOADING_API_URL__).replace(/\/$/, '');
    const meta = root.document && root.document.querySelector('meta[name="loading-api-base"]');
    if (meta && meta.content) return meta.content.replace(/\/$/, '');
    throw new BackendError(ErrorType.SCHEMA_ERROR, 'VITE_LOADING_API_URL is not configured');
  }

  function validateLoadingResult(value) {
    if (!value || typeof value !== 'object') throw new BackendError(ErrorType.SCHEMA_ERROR, 'LoadingResult must be an object');
    const missing = ['version', 'container', 'cargo', 'scene', 'sequence', 'repair'].filter(key => !(key in value));
    if (missing.length) throw new BackendError(ErrorType.SCHEMA_ERROR, `LoadingResult missing: ${missing.join(', ')}`);
    if (value.version !== 'BLK007C') throw new BackendError(ErrorType.SCHEMA_ERROR, `Unsupported LoadingResult version: ${value.version}`);
    if (!Array.isArray(value.cargo) || !value.scene || !Array.isArray(value.scene.objects)) {
      throw new BackendError(ErrorType.SCHEMA_ERROR, 'Invalid cargo or scene.objects');
    }
    if (!value.sequence || !Array.isArray(value.sequence.steps) || !value.repair || !Array.isArray(value.repair.groups)) {
      throw new BackendError(ErrorType.SCHEMA_ERROR, 'Invalid sequence or repair groups');
    }
    value.cargo.forEach(item => {
      const product = item.productDimensions;
      const occupied = item.occupiedDimensions;
      const axes = item.axisDefinition;
      if (!product || !occupied || !axes ||
          !['length', 'width', 'height'].every(key => Number(product[key]) > 0) ||
          !['width', 'depth', 'height'].every(key => Number(occupied[key]) > 0)) {
        throw new BackendError(ErrorType.SCHEMA_ERROR, `Invalid cargo dimensions: ${item.sku || item.id || 'unknown'}`);
      }
    });
    return value;
  }

  async function requestJson(path, init, timeoutMs) {
    const controller = new AbortController();
    const userSignal = init && init.signal;
    if (userSignal) {
      if (userSignal.aborted) {
        throw new BackendError(ErrorType.ABORTED || 'ABORTED', '用户已终止算柜推演');
      }
      userSignal.addEventListener('abort', () => controller.abort());
    }
    const timer = setTimeout(() => controller.abort(), timeoutMs || LOADING_JOB_TIMEOUT_MS);
    try {
      let response;
      const fetchInit = Object.assign({ cache: 'no-store' }, init || {}, { signal: controller.signal });
      delete fetchInit.signal; // ensure single signal attached
      fetchInit.signal = controller.signal;
      // 部署层或 SaaS 登录态注入 Bearer Token：优先读取 window.__AICIVS_JWT__，
      // 其次回退 window.__AICIVS_API_TOKEN__；默认不注入，保持本机同源无认证。
      // 兜底：登录态可能只存在 localStorage（页面分包/加载顺序不同会导致全局未设置），
      // 否则 POST /loading/jobs 会因缺 Authorization 被服务端判 401。
      let apiToken = root.__AICIVS_JWT__ || root.__AICIVS_API_TOKEN__;
      if (!apiToken) {
        try {
          apiToken = (root.localStorage && (root.localStorage.getItem('aicivs_jwt')
            || root.localStorage.getItem('aicivs_api_token'))) || '';
          if (apiToken) root.__AICIVS_JWT__ = apiToken;
        } catch (_) { apiToken = ''; }
      }
      if (apiToken) {
        const existingHeaders = fetchInit.headers || {};
        if (!existingHeaders.Authorization && !existingHeaders.authorization) {
          fetchInit.headers = Object.assign({}, existingHeaders, {
            Authorization: `Bearer ${apiToken}`
          });
        }
      }
      try { response = await root.fetch(`${configuredBase()}${path}`, fetchInit); }
      catch (error) {
        if (userSignal && userSignal.aborted) {
          throw new BackendError(ErrorType.ABORTED || 'ABORTED', '用户已终止算柜推演');
        }
        if (error && error.name === 'AbortError') throw new BackendError(ErrorType.TIMEOUT, 'Backend request timed out');
        throw new BackendError(ErrorType.NETWORK_ERROR, error && error.message ? error.message : 'Network request failed');
      }
      if (!response.ok) {
        let details = null;
        try { details = await response.json(); } catch (_) { /* non-JSON error response */ }
        const message = details && (details.error || details.message)
          ? `HTTP ${response.status}: ${details.error || details.message}`
          : `HTTP ${response.status}`;
        if ((response.status === 402 || response.status === 403) && root.SaasClient && typeof root.SaasClient.handleQuotaExceeded === 'function') {
          root.SaasClient.handleQuotaExceeded(response.status, details);
        }
        if (response.status === 401) {
          // 未登录/登录态过期：不能笼统报"算柜失败"，必须明确提示并引导登录
          if (root.SaasClient && typeof root.SaasClient.openAuthModal === 'function'
              && !root.__AICIVS_AUTH_PROMPTED__) {
            root.__AICIVS_AUTH_PROMPTED__ = true;
            try { root.SaasClient.openAuthModal('login'); } catch (_) {}
            setTimeout(function () { root.__AICIVS_AUTH_PROMPTED__ = false; }, 3000);
          }
          throw new BackendError(ErrorType.AUTH_REQUIRED, '请先登录后再算柜（登录态缺失或已过期）', 401, details);
        }
        const type = response.status === 422 || (details && details.category === 'INPUT_CONSTRAINT')
          ? ErrorType.INPUT_CONSTRAINT : ErrorType.SERVER_ERROR;
        throw new BackendError(type, message, response.status, details);
      }
      try {
        const json = await response.json();
        if (json && json.metrics && json.metrics.entitlements && root.SaasClient && typeof root.SaasClient.updateEntitlements === 'function') {
          root.SaasClient.updateEntitlements(json.metrics.entitlements);
          root.SaasClient.refreshUi();
        }
        return json;
      }
      catch (_) { throw new BackendError(ErrorType.INVALID_RESULT, 'Backend returned non-JSON content'); }
    } finally { clearTimeout(timer); }
  }

  async function checkHealth() {
    try {
      const value = await requestJson('/loading/health', {}, 5000);
      return value.status === 'ok' || value.status === 'healthy' ? BackendStatus.ONLINE : BackendStatus.OFFLINE;
    } catch (_) { return BackendStatus.OFFLINE; }
  }

  async function createJob(payload, options = {}) {
    const headers = { 'Content-Type': 'application/json' };
    if (options.idempotencyKey) headers['Idempotency-Key'] = String(options.idempotencyKey);
    const result = await requestJson('/loading/jobs', {
      method: 'POST', headers, body: JSON.stringify(payload),
      signal: options.signal
    }, LOADING_JOB_TIMEOUT_MS);
    if (!result || typeof result.job_id !== 'string') throw new BackendError(ErrorType.INVALID_RESULT, 'Create-job response has no job_id');
    return result.job_id;
  }

  async function getResult(jobId, options = {}) {
    return validateLoadingResult(await requestJson(`/loading/${encodeURIComponent(jobId)}`, { signal: options.signal }, LOADING_JOB_TIMEOUT_MS));
  }

  // 多方案对比：按序号取同一 job 的备选方案完整 LoadingResult。
  // 推荐方案（index 指向 recommended 项）由后端直接复用主记录，切换无重算成本。
  async function getPlan(jobId, index, options = {}) {
    return validateLoadingResult(await requestJson(
      `/loading/${encodeURIComponent(jobId)}/plans/${encodeURIComponent(index)}`,
      { signal: options.signal }, LOADING_JOB_TIMEOUT_MS));
  }

  async function getHighlight(jobId, type, id) {
    return requestJson(`/loading/${encodeURIComponent(jobId)}/highlight?type=${encodeURIComponent(type)}&id=${encodeURIComponent(id)}`, {}, 10000);
  }

  async function loadMock() {
    let response;
    try { response = await root.fetch('/frontend/mock/demo_loading_result.json', { cache: 'no-store' }); }
    catch (error) { throw new BackendError(ErrorType.NETWORK_ERROR, error.message || 'Mock file unavailable'); }
    if (!response.ok) throw new BackendError(ErrorType.SERVER_ERROR, `Mock HTTP ${response.status}`, response.status);
    return validateLoadingResult(await response.json());
  }

  async function calculate(payload, options = {}) {
    if (getMode() === CalculationMode.MOCK) return loadMock();
    const jobId = await createJob(payload, options);
    return getResult(jobId, options);
  }

  function sceneObjects(result) {
    const validated = validateLoadingResult(result);
    const cargoById = new Map(validated.cargo.map(item => [item.id, item]));
    return validated.scene.objects.map(object => {
      const metadata = Object.assign({}, object.metadata);
      const cargo = cargoById.get(object.uuid);
      if (!metadata.orientation && cargo && cargo.rotation) metadata.orientation = cargo.rotation.orientation;
      return {
        uuid: object.uuid, position: object.position.slice(), scale: object.scale.slice(),
        rotation: object.rotation.slice(), material: Object.assign({}, object.style), metadata
      };
    });
  }

  // 渐进式推演：后端实验接口；404/不可用时由调用方回退同步 calculate。
  async function getProgress(jobId, cursor, options) {
    return requestJson(
      `/loading/${encodeURIComponent(jobId)}/progress?cursor=${encodeURIComponent(cursor || 0)}`,
      { signal: options && options.signal }, 15000);
  }

  async function createProgressiveJob(payload, options) {
    const result = await requestJson('/loading/jobs/progressive', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload),
      signal: options && options.signal
    }, LOADING_JOB_TIMEOUT_MS);
    if (!result || typeof result.job_id !== 'string') throw new BackendError(ErrorType.INVALID_RESULT, 'Progressive job has no job_id');
    return result.job_id;
  }

  async function calculateProgressive(payload, onProgress, options = {}) {
    const jobId = await createProgressiveJob(payload, options);
    let lastGeneration = -1;
    let lastPlaced = -1;
    for (;;) {
      if (options.signal && options.signal.aborted) {
        throw new BackendError(ErrorType.ABORTED || 'ABORTED', '用户已终止算柜推演');
      }
      const progress = await getProgress(jobId, 0, options);
      const generation = Number(progress.generation || 0);
      const placed = Number(progress.placed || 0);
      if (generation !== lastGeneration || placed !== lastPlaced || (progress.items || []).length) {
        if (typeof onProgress === 'function') onProgress(progress);
        lastGeneration = generation;
        lastPlaced = placed;
      }
      if (progress.status === 'FAILED') {
        throw new BackendError(ErrorType.SERVER_ERROR, progress.error || '渐进式推演失败');
      }
      if (progress.status === 'COMPLETE') break;
      await new Promise(resolve => setTimeout(resolve, 300));
    }
    return getResult(jobId, options);
  }

  function animationFrames(result) {
    return validateLoadingResult(result).animation.frames.map(frame => ({
      step: frame.step, objects: frame.objects.slice(), from: frame.from.slice(), to: frame.to.slice(),
      duration: frame.duration, movements: (frame.movements || []).map(m => ({ object: m.object, from: m.from.slice(), to: m.to.slice() }))
    }));
  }

  function cargoDetail(cargo) {
    const product = cargo.productDimensions;
    const occupied = cargo.occupiedDimensions;
    return {
      productDimensions: Object.assign({}, product),
      occupiedDimensions: Object.assign({}, occupied),
      axisDefinition: Object.assign({}, cargo.axisDefinition),
      productLabel: '规格尺寸(长×宽×高)',
      occupiedLabel: '占用空间'
    };
  }

  // Export-facing rows deliberately use physical product dimensions. Placement
  // AABB remains available under the explicitly named occupied-space columns.
  function cargoExportRows(result) {
    return validateLoadingResult(result).cargo.map(cargo => ({
      SKU: cargo.sku,
      '产品长(mm)': Math.round(cargo.productDimensions.length * 1000),
      '产品宽(mm)': Math.round(cargo.productDimensions.width * 1000),
      '产品高(mm)': Math.round(cargo.productDimensions.height * 1000),
      '占用宽(mm)': Math.round(cargo.occupiedDimensions.width * 1000),
      '占用深(mm)': Math.round(cargo.occupiedDimensions.depth * 1000),
      '占用高(mm)': Math.round(cargo.occupiedDimensions.height * 1000)
    }));
  }

  return { CalculationMode, BackendStatus, ErrorType, BackendError, getMode, configuredBase,
    validateLoadingResult, requestJson, checkHealth, createJob, getResult, getPlan, getHighlight,
    loadMock, calculate, calculateProgressive, getProgress, sceneObjects,
    animationFrames, cargoDetail, cargoExportRows };
});
