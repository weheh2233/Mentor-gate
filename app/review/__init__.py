"""发布风险审查模块。

Phase 0 只包含确定性的 diff 提取器：输入仓库 + base/head，
输出结构化的变更事实（ChangeFacts）。不调模型、不连数据库。
"""