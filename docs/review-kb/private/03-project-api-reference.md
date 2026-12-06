# AI-bot 接口参考

除 `/auth/register`、`/auth/login` 外，接口要求 `Authorization: Bearer <JWT>`。

## 认证 /auth

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/auth/register` | 注册并返回 token |
| POST | `/auth/login` | 登录并返回 token |
| POST | `/auth/password` | 修改当前用户密码 |
| GET | `/auth/me` | 当前用户信息 |

## 文档 /documents

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/documents` | 上传文档，返回 202 和 `status=pending` |
| GET | `/documents` | 当前用户可见文档列表（global + 自己 private） |
| GET | `/documents/{doc_id}` | 文档详情与入库状态 |
| DELETE | `/documents/{doc_id}` | 删除文档及原始文件 |

上传为 multipart：

- `file`：必填；
- `scope`：`private`（默认）或 `global`；global 仅管理员可传；
- `title`：可选，默认文件名。

状态：`pending / parsing / chunking / indexing / ready / failed`。

错误码：

- 403：非管理员上传 global；
- 413：超过 `max_upload_bytes`；
- 415：不支持的格式；
- 422：空文件。

## 个人模型设置 /settings

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/settings/model` | 返回当前配置状态（不返回明文 Key） |
| PUT | `/settings/model` | 保存 base_url、model_name、api_key |
| DELETE | `/settings/model` | 删除个人模型配置 |
| POST | `/settings/model/test` | 测试连接，不保存 |
| GET | `/settings/repo` | 当前账号绑定的仓库（未绑定返回 configured=false） |
| PUT | `/settings/repo` | 绑定本地仓库路径，校验父目录/目录/Git 仓库 |
| DELETE | `/settings/repo` | 解除仓库绑定 |

`PUT /settings/repo` 请求体：`{"path": "服务器绝对路径", "name": "可选展示名"}`。
路径必须位于 `AGENT_CODE_REPO_PARENT` 下，且是 Git 仓库；一个账号最多绑定一个仓库。

## 角色 /personas

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/personas` | 角色列表 |
| POST | `/personas` | 新建角色 |
| PATCH | `/personas/{persona_id}` | 修改角色 |
| DELETE | `/personas/{persona_id}` | 删除角色 |
| GET/PATCH | `/users/me/default-persona` | 当前用户默认角色 |
| GET/PATCH | `/conversations/{thread_id}/persona` | 会话角色快照 |

## 会话 /conversations

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/conversations` | 会话列表 |
| GET | `/conversations/search` | 按标题与内容搜索 |
| GET | `/conversations/{thread_id}` | 会话详情 |
| PATCH | `/conversations/{thread_id}` | 重命名 |
| PATCH | `/conversations/{thread_id}/metadata` | 收藏/标签 |
| DELETE | `/conversations/{thread_id}` | 删除会话 |

## 聊天 /chat

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/chat` | 非流式回复 |
| POST | `/chat/stream` | SSE 流式回复 |
| POST | `/chat/resume` | 恢复 HITL 暂停的回复 |
| POST | `/chat/turns/{turn_id}/pause` | 暂停生成 |
| POST | `/chat/turns/{turn_id}/resume` | 恢复生成 |
| POST | `/chat/turns/{turn_id}/cancel` | 取消生成 |

鉴权与隔离：会话、私有文档、长期记忆都按 `owner_id` 隔离；外部 `thread_id` 会绑定到当前用户。

## 发布风险审查

v1 未暴露 HTTP 路由，通过 CLI 运行：

```text
python -m app.review.cli --repo <path> --base <sha> --head <sha> [--out <dir>] [--no-llm] [--user-id <id>]
```