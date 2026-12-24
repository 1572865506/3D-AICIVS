"""装柜任务导出清单路由（返回布局与顺序导出文件清单元数据）。

用途：响应 GET /api/v1/loading/{job_id}/export，返回稳定导出清单结构。
输入/输出：job record dict -> {"version", "layout_file", "sequence_file", "job_id"}。
被谁调用：backend/api/service.py（LoadingAPIService.get_subresource）。
"""


def get_export(record):
    job = record["id"]
    return {
        "version": "BLK007C",
        "layout_file": f"{job}_layout.json",
        "sequence_file": f"{job}_sequence.json",
        "job_id": job,
    }
