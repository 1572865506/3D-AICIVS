/**
 * draftStore.js — 工作区草稿防抖持久化模块
 *
 * 用途：
 * - 自动防抖（500ms）保存工作区状态 `{ manifest, containerType, palletMode, tolerancePreset, savedAt }`
 *   至 localStorage（键名 `aicivs_workspace_draft_v1`），防止页面意外刷新丢失货单配置；
 * - 所有 localStorage 读写操作均包裹 try/catch，确保无痕模式或配额超限时绝不崩溃。
 *
 * 导出：UMD 挂载 window.DraftStore（同时支持 CommonJS module.exports）。
 */
(function (root, factory) {
  const api = factory(root);
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.DraftStore = api;
})(typeof window !== 'undefined' ? window : globalThis, function (root) {
  'use strict';

  const STORAGE_KEY = 'aicivs_workspace_draft_v1';
  const DEBOUNCE_MS = 500;

  function buildPayload(data) {
    const src = (data && typeof data === 'object') ? data : {};
    return {
      manifest: Array.isArray(src.manifest) ? src.manifest : [],
      containerType: src.containerType != null ? String(src.containerType) : '',
      palletMode: Boolean(src.palletMode),
      tolerancePreset: src.tolerancePreset != null ? String(src.tolerancePreset) : '',
      savedAt: typeof src.savedAt === 'number' ? src.savedAt : Date.now(),
    };
  }

  function createDraftStore(options) {
    const cfg = options || {};
    const key = cfg.storageKey || STORAGE_KEY;
    const debounceMs = typeof cfg.debounceMs === 'number' ? cfg.debounceMs : DEBOUNCE_MS;
    let timer = null;

    function getStorage() {
      try {
        if (cfg.storage) return cfg.storage;
        return root && root.localStorage ? root.localStorage : null;
      } catch (_) {
        return null;
      }
    }

    function cancelPending() {
      if (timer !== null) {
        clearTimeout(timer);
        timer = null;
      }
    }

    function saveImmediate(data) {
      cancelPending();
      const storage = getStorage();
      if (!storage || typeof storage.setItem !== 'function') return false;
      try {
        const payload = buildPayload(data);
        storage.setItem(key, JSON.stringify(payload));
        return true;
      } catch (_) {
        return false;
      }
    }

    function save(data) {
      cancelPending();
      const snapshot = buildPayload(data);
      timer = setTimeout(function () {
        timer = null;
        saveImmediate(snapshot);
      }, debounceMs);
      return true;
    }

    function load() {
      const storage = getStorage();
      if (!storage || typeof storage.getItem !== 'function') return null;
      try {
        const raw = storage.getItem(key);
        if (!raw) return null;
        const parsed = JSON.parse(raw);
        if (!parsed || typeof parsed !== 'object') return null;
        return buildPayload(parsed);
      } catch (_) {
        return null;
      }
    }

    function hasDraft() {
      return load() !== null;
    }

    function clear() {
      cancelPending();
      const storage = getStorage();
      if (!storage || typeof storage.removeItem !== 'function') return false;
      try {
        storage.removeItem(key);
        return true;
      } catch (_) {
        return false;
      }
    }

    return {
      STORAGE_KEY: key,
      DEBOUNCE_MS: debounceMs,
      save,
      saveImmediate,
      load,
      hasDraft,
      clear,
      createDraftStore,
    };
  }

  return createDraftStore({});
});
