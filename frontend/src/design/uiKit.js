/**
 * uiKit.js — 3D-AICIVS 轻量声明式原生组件工厂
 *
 * 用途：
 * - 提供安全 DOM 构建辅助（textContent 防 XSS）与标准化组件构造器；
 * - 提供 createScaleSwitcher() 统一倍率切换器（与 ViewportScale 双向绑定并监听 aicivs:scalechange）。
 *
 * 导出：UMD 挂载 window.UIKit（同时支持 CommonJS module.exports）。
 */
(function (root, factory) {
  const api = factory(root);
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.UIKit = api;
})(typeof window !== 'undefined' ? window : globalThis, function (root) {
  'use strict';

  const DEFAULT_SCALE_OPTIONS = Object.freeze([
    { mode: 'auto', label: '自动', title: '根据当前视口相对 1920×1080 自动匹配倍率' },
    { mode: '1', label: '1x', title: '1080P 基准 (1x)' },
    { mode: '1.5', label: '1.5x', title: '2K 视口 (1.5x)' },
    { mode: '2', label: '2x', title: '4K 视口 (2x)' },
    { mode: '3', label: '3x', title: '6K 视口 (3x)' },
    { mode: '4', label: '4x', title: '8K 视口 (4x)' },
  ]);

  function getDoc(customDoc) {
    return customDoc || (root && root.document) || null;
  }

  function createElement(tag, attrs, children, customDoc) {
    const doc = getDoc(customDoc);
    if (!doc || typeof doc.createElement !== 'function') return null;
    const el = doc.createElement(tag);
    if (attrs && typeof attrs === 'object') {
      Object.keys(attrs).forEach(function (k) {
        const v = attrs[k];
        if (v === undefined || v === null || v === false) return;
        if (k === 'className') el.className = String(v);
        else if (k === 'text') el.textContent = String(v);
        else if (k === 'dataset' && typeof v === 'object') {
          Object.keys(v).forEach(function (dk) { el.setAttribute('data-' + dk, String(v[dk])); });
        } else if (k.slice(0, 2) === 'on' && typeof v === 'function') {
          el.addEventListener(k.slice(2).toLowerCase(), v);
        } else if (k === 'disabled' && v === true) {
          el.disabled = true;
        } else {
          el.setAttribute(k, v === true ? '' : String(v));
        }
      });
    }
    const list = Array.isArray(children) ? children : (children !== undefined && children !== null ? [children] : []);
    list.forEach(function (child) {
      if (child === undefined || child === null || child === false) return;
      if (typeof child === 'string' || typeof child === 'number') {
        el.appendChild(doc.createTextNode(String(child)));
      } else {
        el.appendChild(child);
      }
    });
    return el;
  }

  function createIcon(name, opts, customDoc) {
    if (root && root.UIIcons && typeof root.UIIcons.createIcon === 'function') {
      return root.UIIcons.createIcon(name, opts, customDoc || getDoc(customDoc));
    }
    return null;
  }

  function createButton(opts, customDoc) {
    const o = opts || {};
    const cls = ['ui-btn'];
    if (o.variant) cls.push('ui-btn--' + o.variant);
    if (o.size) cls.push('ui-btn--' + o.size);
    if (o.iconOnly) cls.push('ui-btn--icon');
    if (o.active) cls.push('is-active');
    if (o.selected) cls.push('is-selected');
    if (o.className) cls.push(o.className);
    const children = [];
    if (o.icon) {
      const iconEl = createIcon(o.icon, { size: o.iconSize || 'sm' }, customDoc);
      if (iconEl) children.push(iconEl);
    }
    if (o.label) children.push(o.label);
    if (o.children) children.push(o.children);
    return createElement('button', {
      type: o.type || 'button',
      id: o.id,
      className: cls.join(' '),
      title: o.title,
      disabled: Boolean(o.disabled),
      onClick: o.onClick,
    }, children, customDoc);
  }

  function createBadge(opts, customDoc) {
    const o = opts || {};
    const cls = ['ui-badge'];
    if (o.tone) cls.push('ui-badge--' + o.tone);
    if (o.className) cls.push(o.className);
    return createElement('span', {
      id: o.id,
      className: cls.join(' '),
      text: o.label || '',
    }, null, customDoc);
  }

  function createEmptyState(opts, customDoc) {
    const o = opts || {};
    const nodes = [
      createElement('div', { className: 'ui-empty-title', text: o.title || '暂无数据' }, null, customDoc),
    ];
    if (o.description) {
      nodes.push(createElement('div', { className: 'ui-empty-desc', text: o.description }, null, customDoc));
    }
    if (o.action) {
      nodes.push(o.action);
    }
    return createElement('div', { className: 'ui-empty' }, nodes, customDoc);
  }

  function createProgress(opts, customDoc) {
    const o = opts || {};
    const pct = Math.max(0, Math.min(100, Number(o.value) || 0));
    const cls = ['ui-progress'];
    if (o.tone) cls.push('ui-progress--' + o.tone);
    const fill = createElement('div', { className: 'ui-progress-fill' }, null, customDoc);
    if (fill && fill.style) fill.style.width = pct + '%';
    const track = createElement('div', { className: cls.join(' '), role: 'progressbar', 'aria-valuemin': '0', 'aria-valuemax': '100', 'aria-valuenow': String(pct) }, fill, customDoc);
    return track;
  }

  function createScaleSwitcher(opts, customDoc) {
    const o = opts || {};
    const doc = getDoc(customDoc);
    const vs = o.viewportScale || (root && root.ViewportScale) || null;
    const options = DEFAULT_SCALE_OPTIONS;

    const wrap = createElement('div', {
      className: o.compact ? 'ui-segmented ui-scale-switcher is-compact' : 'ui-segmented ui-scale-switcher',
      role: 'group',
      'aria-label': '界面缩放倍率',
    }, null, doc);
    if (!wrap) return null;

    const btnMap = {};
    options.forEach(function (item) {
      const btn = createElement('button', {
        type: 'button',
        className: 'ui-seg-btn',
        title: item.title,
        text: item.label,
        dataset: { scaleMode: item.mode },
        onClick: function () {
          const state = vs && typeof vs.setMode === 'function' ? vs.setMode(item.mode) : { mode: item.mode, scale: Number(item.mode) || 1 };
          sync();
          if (typeof o.onChange === 'function') o.onChange(state);
        },
      }, null, doc);
      btnMap[item.mode] = btn;
      wrap.appendChild(btn);
    });

    function sync() {
      const mode = vs && typeof vs.getMode === 'function' ? vs.getMode() : 'auto';
      Object.keys(btnMap).forEach(function (m) {
        const b = btnMap[m];
        if (b && b.classList) b.classList.toggle('is-active', m === mode);
        if (b && typeof b.setAttribute === 'function') b.setAttribute('aria-pressed', m === mode ? 'true' : 'false');
      });
    }

    if (root && typeof root.addEventListener === 'function') {
      root.addEventListener('aicivs:scalechange', sync);
    }
    sync();
    return wrap;
  }

  return {
    DEFAULT_SCALE_OPTIONS,
    createElement,
    createIcon,
    createButton,
    createBadge,
    createEmptyState,
    createProgress,
    createScaleSwitcher,
  };
});
