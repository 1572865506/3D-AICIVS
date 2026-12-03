# frontend/_attic — 历史孤岛前端模块归档区

本目录用于存放经审计确认**零外部引用**的历史前端模块（使用 `git mv` 迁移以保留完整 Git 变更历史）。

## 归档清单（Sprint 3）

| 文件名 | 原路径 | 归档原因 |
|:---|:---|:---|
| `main.js` | `frontend/src/main.js` | 早期 ES Module 入口原型，当前生产入口已收口至 `index.html` 与模块化脚本体系，全仓零引用 |
| `sceneManager.js` | `frontend/src/sceneManager.js` | 早期 3D 场景封装原型，已被 `visualizationCore.js` / `instancedCargoRenderer.js` 替代，全仓零引用 |
| `stateManager.js` | `frontend/src/stateManager.js` | 早期状态管理原型，已被 `workflow/workflowStore.js` 及前端状态流替代，全仓零引用 |
| `uiHandlers.js` | `frontend/src/uiHandlers.js` | 早期 UI 事件绑定原型，已被 `ui/` 目录模块化组件替代，全仓零引用 |
| `dataImportExport.js` | `frontend/src/dataImportExport.js` | 早期导入导出原型，已被 `manifestWorkflow.js` / `loadingReportExport.js` 替代，全仓零引用 |

## 观察期规则

1. **只读归档**：严禁在生产页面（`index.html`）或活跃模块（`frontend/src/`）中重新引入本目录下的任何文件。
2. **观察周期**：本批次归档文件保留 **2 个完整迭代周期（或 30 天）** 作为观察期；期间若确认无任何历史分支或外部脚本依赖，可在后续架构清理中安全删除。
3. **回溯方式**：所有文件均通过 `git mv` 迁移，如需追溯历史提交请使用 `git log --follow frontend/_attic/<filename>`。
