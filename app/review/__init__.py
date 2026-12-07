"""发布风险审查模块。

分层：
- diff/       git 只读、diff 解析、检测器、ChangeFacts
- workflow/   ReviewState、scope、确定性检查、图、报告
- agents/     diff_analyst、doc_researcher、检索支撑与工具
- jobs/       任务队列、worker、提交服务、事件总线
- cli.py      CLI 入口
- types.py    共享值对象
- paths.py    路径分类规则
"""