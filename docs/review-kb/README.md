# 发布风险审查 · 文档库上传包

这个目录是给 RAG 知识库准备的上传材料，不是产品代码的一部分。

## 目录

```text
review-kb/
├── global/    # 团队公有文档：管理员上传，scope=global
└── private/   # 本项目文档：仓库 owner 账号上传，scope=private
```

## 上传规则

| 目录 | scope | 上传账号 | 谁能检索到 |
|---|---|---|---|
| `global/` | `global` | 管理员 | 所有账号 |
| `private/` | `private` | 仓库 owner 账号 | 只有该 owner |

产品前提：**一个账号 = 一个代码仓库/项目（1 对 1）**。私有文档的 `owner_id` 就是项目命名空间。

## 建议上传顺序

1. 管理员先传 `global/` 下 5 篇；
2. 用仓库 owner 账号传 `private/` 下 5 篇（`06-testing-guide.md` 可选）；
3. 等待 `documents.status = ready`；
4. 跑审查时传 `--user-id <owner_id>`。

## 文档清单

### global（5 篇）

- `01-release-rollback-standard.md` — 发布、灰度与回滚规范
- `02-config-change-standard.md` — 配置变更规范
- `03-api-change-standard.md` — API 变更规范
- `04-db-migration-standard.md` — 数据库迁移规范
- `05-dependency-upgrade-standard.md` — 依赖升级规范

### private（5 + 1 可选）

- `01-project-architecture.md` — 项目架构说明
- `02-project-config-reference.md` — 配置项参考（最重要）
- `03-project-api-reference.md` — 接口参考
- `04-project-deploy-runbook.md` — 部署与运行手册
- `05-project-migration-history.md` — 迁移历史与回滚
- `06-testing-guide.md` — 测试说明（可选）

## 上传后验证

```sql
select id, title, scope, owner_id, status
from documents
order by id desc;
```

确认 `status='ready'` 后，用仓库 owner 账号跑：

```powershell
.\.venv\Scripts\python.exe -m app.review.cli --repo . --base HEAD~1 --head HEAD --user-id <owner_id>
```

重点检查 `report.json`：

- `doc_findings` 是否非空；
- `doc_missing` 是否只剩确实没写文档的实体；
- 执行轨迹里 `doc_researcher.queries` 是否出现改写。

## 内容边界

- global 只写跨仓库通用规范，不写某个项目的具体参数值；
- private 可以写本项目的配置键、路由、迁移 revision，但不要写密钥、token、客户数据；
- 文档统一用 Markdown，标题层级清晰（chunker 按标题切块）。