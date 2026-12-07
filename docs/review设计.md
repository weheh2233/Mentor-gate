> **2026-12-07 状态**：审查 v1 已跑通；risk/verifier 与评估集暂缓。当前优先 D2：
> 前端新会话模式弹窗 + `POST /release-review/stream`（node 级进度）+ 报告落盘。
> 契约见 `docs/多Agent架构-v2.md`。本文是实现前的设计讲解，保留作技术参考。

好，这次抛开代码细节，按“**它解决什么问题 → 怎么解决**”来讲。先手工演算一遍，再逐文件讲。

---

## 0. 先手工演算一遍：一个 diff 是怎么变成 JSON 的

假设输入是这段 diff：

```diff
diff --git a/app/config.py b/app/config.py
--- a/app/config.py
+++ b/app/config.py
@@ -10,2 +10,2 @@ class Settings:
     api_key: str = "old"
-    timeout: int = 10
+    timeout: int = 20
```

### 第一步：parser 逐行读

parser 像一个带两个书签的读者：

- `old_no` = 下一行在**旧文件**里的行号
- `new_no` = 下一行在**新文件**里的行号
- `old_seen` / `new_seen` = 这个 hunk 已经消费了多少行

读到 `@@ -10,2 +10,2 @@` 时，它说：“这段变更从旧文件第 10 行、新文件第 10 行开始；旧侧有 2 行，新侧有 2 行。”于是书签都放在 10，已读计数清零。

然后逐行：

| 读到的行 | 行首 | 类型 | old_line | new_line | 书签动作 |
|---|---|---|---|---|---|
| ` api_key...` | 空格 | context | 10 | 10 | 两个书签都 +1 |
| `-    timeout...` | `-` | del | 11 | 无 | 旧书签 +1 |
| `+    timeout...` | `+` | add | 无 | 11 | 新书签 +1 |

读到第三行时：旧侧已读 2 = 声明 2，新侧已读 2 = 声明 2，**这个 hunk 结束**。后面的行要么是下一个 hunk，要么是下一个文件。

### 第二步：detectors 在行上找事实

配置键检测器看到 `- timeout: 10` 和 `+ timeout: 20`，发现键名相同，配对成一条：

```json
{"file": "app/config.py", "key": "timeout", "line": 11,
 "old_value": "10", "new_value": "20"}
```

符号检测器看这两行不是 `def/class`，什么也不报。

### 第三步：汇总成 ChangeFacts

```json
{
  "base": "a1b2...", "head": "c3d4...",
  "files": [{"path": "app/config.py", "status": "modified", ...}],
  "config_keys": [{"key": "timeout", "old_value": "10", "new_value": "20", ...}],
  "symbols": [], "migrations": [], "dependencies": [], "tests_touched": [],
  "gaps": [],
  "totals": {"files": 1, "additions": 1, "deletions": 1, "binary_files": 0}
}
```

整条链就这一件事：**diff 文本 → 带行号的结构化事实**。下面逐文件讲。

---

## 1. `types.py`：所有数据的“形状”

### 它解决什么问题

后面有解析器、5 个检测器、未来的 LLM 节点、报告生成器，如果大家都用裸 dict，字段名拼错、少传字段、形状漂移都没人管。所以先定义一组**值对象**，大家只生产和消费这些对象。

### 关键原理

**`@dataclass(frozen=True)`**

- `dataclass` 是“自动生成 `__init__`、`__eq__`、`__repr__`”的语法糖，省去手写样板；
- `frozen=True` 让对象创建后不可修改，赋值会直接抛异常。好处是：并行节点（Phase 1 的 `diff_analyst` 和 `doc_researcher`）拿到同一个 `ChangeFacts` 时，谁也不能偷偷改它；
- 不可变对象还有个副作用：可以安全地当字典 key、被缓存、跨线程共享。

**对象层级**

```text
ChangeFacts               一次审查的总原料
├── ChangedFile[]         每个文件一行摘要（路径、状态、增删数、语言）
├── SymbolChange[]        新增/删除了哪些函数、类
├── ConfigKeyChange[]     哪些配置键变了
├── MigrationChange[]     迁移文件及其 revision/操作
├── DependencyChange[]    依赖版本变化
├── TestTouch[]           碰了哪些测试文件、新增哪些用例
└── Gap[]                 “没覆盖到”的部分
```

另外有几个内部类型不直接进 `ChangeFacts`：

- `FileDiff` = 文件摘要 + 若干 `Hunk`；
- `Hunk` = 一段 `@@` 变更块；
- `HunkLine` = 一行，带它在旧文件和新文件的**两个行号**。

`HunkLine` 是整条链的“最小事实单元”——后面所有 `file:line` 引用都源于它。

**`to_dict()` 为什么这么写**

三个原因：

1. **`asdict` 转成普通 dict**，方便落 JSON；
2. **排序**：`files` 按路径、`config_keys` 按 `(文件, 行号, 键)`……因为 Python 的 dict 顺序取决于构造顺序，不排序的话“同一个 commit 跑两次 JSON 是否一致”就不保证。契约里要求可重复，排序放在出口最省心；
3. **`totals` 是算出来的**，不是存的字段。如果同时存汇总数和文件列表，就可能出现“列表 3 个文件、汇总说 4 个”的脏状态。计算属性从根上避免这种不一致。

**为什么 `additions` 是 `int | None`**

二进制文件（图片、压缩包）没有“行”的概念，`git` 自己也统计不了。用 `None` 表示“不知道”，比用 `0`（看起来像没改动）诚实。`totals` 求和时按 0 处理，另外单独数 `binary_files`。

---

## 2. `diff_parser.py`：把文本变成对象

### 它解决什么问题

`git diff` 的输出是一种紧凑文本格式，人类能读，但程序要用就得解析：这个文件是新加的还是改的？每行改在旧文件第几行、新文件第几行？删除的行内容是什么？

### 整体结构：一个状态机

parser 维护四样东西：

- `cur`：**当前正在解析的文件块**（一个可变的 `_FileBuilder`）；
- `hunk`：**当前正在消费的变更块**（一个可变的 `_Hunk`）；
- `old_no/new_no`：两个行号书签；
- `old_seen/new_seen`：当前 hunk 已消费的行数。

主循环每读一行，先问：**当前 hunk 还没消费完吗？** 没消费完，这行一定是内容行；消费完了，这行就只能是文件头或新 hunk 头。

### 核心技巧：为什么不看行首符号判断内容？

直觉做法是“行首 `+` 就是新增、`-` 就是删除”。但有个陷阱：

```diff
-    ++counter
```

删除了一行内容为 `++counter` 的代码，diff 里这一整行是 `-    ++counter`，没问题；但如果内容以 `+` 开头：

```diff
-++counter
```

整行变成 `-++counter`，还是以 `-` 开头，没问题。真正危险的是**新增**一行内容以 `++` 开头：

```diff
+++counter
```

这行以 `+++` 开头，和文件头 `+++ b/path` 长得一模一样。如果只看行首，就会误判成“新文件路径”。

所以 parser 的判断依据是**hunk 头声明的行数**：

```python
if old_seen >= hunk.old_len and new_seen >= hunk.new_len:
    hunk = None   # 这一段消费完了
```

只要还差行没消费，这行无论长什么样都是内容。这个思路叫“按长度读”，比“按形状猜”可靠。

### 行号推进规则

- **context 行**（行首空格）：旧、新文件都有，两个书签都 +1；
- **add 行**（行首 `+`）：只存在于新文件，`old_line=None`，新书签 +1；
- **del 行**（行首 `-`）：只存在于旧文件，`new_line=None`，旧书签 +1；
- **`\ No newline at end of file`**：git 的标记，不对应真实行，直接跳过。

这四条规则决定了报告里所有 `file:line` 能不能对上真实代码。

### 逐函数

**`_unquote(raw)`**

git 输出路径时，如果路径含空格、特殊字符或非 ASCII，可能被引号包起来，里面的字节用八进制转义，比如中文“文”的 UTF-8 字节是 `E6 96 87`，写成 `\346\226\207`。

这个函数手工解码：普通字符按 UTF-8 收集，`\ooo` 还原成一个字节，最后整体 UTF-8 解码。注意不能用 Python 的 `unicode_escape`，它会把字节按 latin-1 解释，中文会乱码。

**`_diff_path(raw)`**

处理 `--- a/foo.py` 里的 `a/foo.py`：去掉 `a/` 或 `b/` 前缀，变成仓库相对路径；`/dev/null` 返回 `None`（表示这一侧不存在，用于新增/删除文件）。

**`_header_paths(header)`**

兜底函数。二进制文件没有 `---/+++` 行（原因见类型说明：二进制没有文本内容，git 只给一行 `Binary files ... differ`）。如果连这行都提取不到路径（比如 `GIT binary patch` 格式），就从 `diff --git a/x b/x` 里按 `" b/"` 切一刀，得到两个路径。它只处理普通路径，带引号的复杂路径由专门的 `Binary files` 正则覆盖。

**`_finish_file(builder, max_lines)`**

把一个解析完的文件块“固化”成 frozen 的 `FileDiff`：

1. 选路径：删除文件用旧路径，其余用新路径（重命名时新路径是目标）；
2. 推断语言：后缀查表，未知归 `other`；
3. 判断锁文件：`package-lock.json` 这类名字查表；
4. 二进制文件把增删数置 `None`；
5. 如果之前触发过截断，生成一条 `Gap`。

**`parse_unified_diff(text)`**

就是上面讲的状态机。文件头部分的处理：

| 读到的行 | 含义 |
|---|---|
| `diff --git` | 新文件块开始，先把上一个文件 flush |
| `new file mode` | 状态改为 `added` |
| `deleted file mode` | 状态改为 `deleted` |
| `rename from/to` | 状态改为 `renamed`，记录旧/新路径 |
| `--- a/x` | 旧路径 |
| `+++ b/x` | 新路径；若是 `/dev/null` 则状态为 `deleted` |
| `Binary files ...` | 标记二进制，顺便提取两边路径 |
| `index / old mode / similarity` | 与事实无关，忽略 |

**截断机制**：每保存一行就 `kept_lines += 1`，超过上限就不存了，但**行号和计数照常推进**。为什么？如果超限后直接停，后面的 hunk 头行号会错位。宁可少存内容，也不能让行号错。

---

## 3. `detectors.py`：在事实行上做规则匹配

### 设计原则

三个字：**召回优先**。每个检测器宁可多报（带 `file:line` 方便核实），不要漏报；精确性由 Phase 2 的 verifier 和人工确认收口。但有一条底线：不能编造——所有结果必须来自 diff 里真实存在的行。

### 核心工具：`_pair_changes`

这是全文件最重要的函数。问题：一次“改值”在 diff 里是**两行**——一行删除旧值、一行新增新值。如果逐行报，报告里会出现两条：“删除了 timeout=10”和“新增了 timeout=20”，既啰嗦又容易误读。

解法：在一个 hunk 内维护一个 `pending` 字典，键是配置键/依赖名，值是 `(旧值, 旧行号)`。

```text
遇到 del 行 → pending[key] = (旧值, 行号)
遇到 add 行 → 查 pending[key]
             有 → 合成一条 old → new，从 pending 删掉
             无 → 纯新增
hunk 结束   → pending 里剩下的就是纯删除
```

类比收银台：顾客把要退的商品放台上（del），拿新商品来结账（add）时如果台上有同名旧商品，就记成“换货”；没对上就是单纯退货。配对范围严格限制在**同一个 hunk**，避免跨文件、跨位置误配。

函数产出五元组 `(key, 旧值, 旧行号, 新值, 新行号)`，配置和依赖检测器共用这套逻辑。

### 逐函数

**`detect_symbols`**

两条正则：

- `^(?:async\s+)?def\s+(\w+)\s*\(` —— 函数（包括 async）；
- `^class\s+(\w+)` —— 类。

`^` 表示必须从第 0 列开始，所以只认**顶层**定义；缩进的方法（`    def method`）不识。这是 v1 的刻意限制：diff-only 判断“方法属于哪个类”需要解析缩进栈，复杂度不值得。行号取变更侧：新增用 `new_line`，删除用 `old_line`。

**`_config_parser(path)`**

按文件类型返回不同的解析函数，统一签名 `一行文本 → (键, 值) 或 None`：

- `.env*`：`KEY=VALUE`，支持可选的 `export`；
- `config.py` / `settings.py`：只认**缩进的类属性**，如 `max_upload_bytes: int = ...`。正则里 `(?::\s*[^=]+)?` 是可选的类型注解，`[^=]+` 保证不会把等号后面的默认值吃掉；
- `.yml/.yaml`：`key: value`；
- `.toml`（除 `pyproject.toml`）：`key = value`；
- 其他文件返回 `None`，整个文件跳过。

`pyproject.toml` 特意排除，因为它归依赖检测管，避免同一个文件被两套规则重复报。

代码里用了 `lambda` 和 `:=`（海象运算符），写法是：

```python
lambda text: ((m.group(1), m.group(2).strip()) if (m := _ENV_RE.match(text)) else None)
```

意思是在条件里顺便把匹配结果赋给 `m`，匹配成功返回键值对，失败返回 `None`。这是为了避免为每种文件类型写一个独立的小函数。

**`detect_config_keys`**

对每个文件拿到对应的 parser，逐个 hunk 调 `_pair_changes`，把五元组转成 `ConfigKeyChange`。`line` 优先取新行号（改完之后键的位置），纯删除才用旧行号。

**`detect_migrations`**

先过路径闸：必须是 `.py` 且路径里同时有 `alembic` 和 `versions` 两段。普通代码里出现 `op.xxx` 不报。

然后从变更侧提取三样东西：

- `revision = "abc123"`：迁移 ID；
- `down_revision = "def456"`：上一个迁移，决定链的顺序；
- `op.add_column(...)` 之类的调用：列出操作类型。

为什么 `op` 正则要写 `^\s*op\.`？因为 alembic 里这些调用缩进在 `def upgrade():` 里面，最初的 `^op\.` 匹配不到，测试直接发现了这个 bug。

删除的迁移看旧侧（`del` 行），其余看新侧（`add` 行）。操作名去重后排序，保证输出稳定。

**`detect_dependencies` + `_dependency_parser`**

支持三种清单：

- `requirements*.txt`：`名字[可选extras] 运算符 版本`；
- `pyproject.toml`：引号里的 `"httpx>=0.27"`；
- `package.json`：值是 semver 的 `"key": "1.2.3"`（用 `~^?数字` 过滤，避免把 `"name": "my-app"` 这种字段当依赖）。

版本串**保留运算符**（`"==0.27.0"` 而不是 `"0.27.0"`），因为 `>=` 和 `==` 的发布风险完全不同。requirements 里没写版本时解析出空串，统一转成 `None`，表示“没有版本约束”。

**`_is_test_path` + `detect_tests`**

判断测试文件用路径，不用函数名：

- 文件名 `test_*.py`、`*_test.py`、`tests.py`；
- 或所在目录叫 `tests` / `unit_tests` / `test`。

为什么？非测试文件里也可能有叫 `test_helper` 的函数，按名字判断会误报。路径是更可靠的信号。

用例名从新增行里抓 `def test_xxx(`，稍后报告里用来写“建议补哪些测试”的对照。

---

## 4. `git_diff.py`：安全地跟 git 说话

### 它解决什么问题

命令行调用是最容易被注入、被环境干扰的地方。这个文件的职责只有三件事：**把参数变成安全命令、把失败变成统一异常、把输出变成可预期的文本**。

### 逐函数

**`_run_git(repo, args, timeout)`**

```python
subprocess.run(["git", "-C", str(repo), *args], ...)
```

两个要点：

1. **参数用 list，不用字符串**。如果用 `shell=True` 拼字符串，用户输入的 `base` 里塞个 `; rm -rf` 就完了。list 形式由操作系统直接分隔参数，没有 shell 解释过程；
2. **超时**：`timeout=30`，防止巨大仓库卡死；超时或 git 不存在都包装成 `GitDiffError`。

失败时把 stderr 前 500 字放进异常消息，用户能直接看懂“为什么失败”。

**`ensure_repo_allowed(repo)`**

解析路径、确认目录存在、确认在 `settings.code_repo_root` 里面。这和在 `code_tools.py` 里给 CodeScout 做的沙箱是同一个思路：**只允许访问配置好的仓库根目录**。这里没有直接复用，是因为 `code_tools` 的函数签名是给 LLM 工具用的，耦合了 `SandboxError`；等以后稳定了可以抽公共模块。

**`resolve_commit(repo, rev)`**

```python
git rev-parse --verify --end-of-options "<rev>^{commit}"
```

三个关键点：

- `--end-of-options`：如果用户传的 `rev` 是 `--output=/tmp/x`，没有这个参数 git 会把它当命令行选项；加上之后，后面的东西一律当“对象名”；
- `--verify`：只接受能唯一解析成一个对象的输入，避免输出多行；
- `^{commit}`：如果不是 commit（比如一个 blob 或 tag 指向别的对象），直接失败。

解析成 40 位 SHA 之后，后面的命令只用 SHA，用户输入不再参与拼接。

**`resolve_merge_base`**

`git merge-base base head` 返回两条分支的**共同祖先**。为什么需要它？看下面。

**`read_unified_diff`**

```python
git -c core.quotepath=false diff --no-color --no-ext-diff --no-textconv --find-renames -U3 A..B
```

每个参数都在防一种“环境导致的输出不稳定”：

| 参数 | 防什么 |
|---|---|
| `--no-color` | 用户配置了颜色，控制码混进文本，解析器全乱 |
| `--no-ext-diff` | 用户配置了外部 diff 工具（如 diff-so-fancy），输出格式完全变了 |
| `--no-textconv` | `.gitattributes` 把二进制配了文本转换，同一份文件每次可能不一样 |
| `--find-renames` | 把“删一个文件+加一个文件”识别成“重命名”，报告更贴近真实意图 |
| `-c core.quotepath=false` | 中文路径不转成八进制转义（空格路径仍会带引号，parser 已处理） |
| `-U3` | 每段变更带 3 行上下文，够检测器判断，又不会太大 |

**为什么用 merge-base**

假设：

```text
        C---D  (head)
       /
A---B
       \
        E---F  (base 分支后来往前走了)
```

`base` 现在指向 F，但 head 是从 B 分出去的。如果直接 `F..D`，git 会认为你在“撤销 E、F 的改动”，完全不是这个 PR 的意图。PR 的语义是“**从分叉点 B 到 head 改了什么**”，所以先算 `merge-base(B)`，再 diff `B..D`。这和 `git diff base...head` 等价，但顺便把 B 的 SHA 存进 `ChangeFacts.merge_base`，报告里能说明比较基准。

---

## 5. `extractor.py`：把零件串起来

总共 50 行左右，就是一条流水线：

```text
1. ensure_repo_allowed   校验路径在允许目录内
2. resolve_commit × 2    把 base/head 解析成完整 SHA
3. resolve_merge_base    找共同祖先（可关闭）
4. read_unified_diff     拿到 diff 文本
5. 超过 5M 字符 → 截断 + 记 gap
6. parse_unified_diff    文本 → list[FileDiff]
7. 五个检测器            全部吃同一份 FileDiff
8. 组装 ChangeFacts
```

几个设计说明：

- **`files` 只存 `d.changed`**：`Hunk`、`HunkLine` 是中间产物，检测器用完就不需要了。下游真正要的“行号事实”已经在 `symbols/config_keys/...` 每个条目里带了 `line` 字段，报告生成器不需要完整 hunk。这样 JSON 体积可控，也让 `ChangeFacts` 保持“结论层”而不是“原始数据层”。
- **为什么截断后还能解析**：parser 是流式的，文本在半路断掉，它只是把当前 hunk 当作“没消费完”然后 flush，已解析出的部分照常输出。截断这件事本身记进 `gaps`，报告必须显示。
- **`gaps` 合并**：这里会汇集来自三处的缺口——diff 太大被截断、解析器不认识的 hunk 头、单文件超过 3000 行。统一放在 `ChangeFacts.gaps`，后续 `verifier` 会把它们转成报告的“未覆盖项”。
- **为什么不做任何判断**：这个函数只回答“改了什么”，不回答“危不危险”。风险判断是后面 LLM 节点的事；Phase 0 的定位是给它们提供**不可编造的事实底座**。

---

## 6. 测试文件：每条测试在守什么

- `test_review_types.py`：守“数据形状”——排序稳定、能直接 JSON 化、二进制文件的 None 不炸求和、hunk 行号结构正确；
- `test_diff_parser.py`：守“文本解析”——每种 diff 形态（增/删/改/重命名/二进制/带空格路径/中文路径/多 hunk/截断）都有对应用例；
- `test_review_detectors.py`：守“规则边界”——既有该报的正例，也有**不该报的反例**（context 行、注释、非迁移路径、非测试路径），防止规则越写越宽；
- `test_review_extractor.py`：守“系统行为”——真实临时仓库端到端、两次运行 JSON 一致、工作区脏了结果不变、坏 revision 报错、仓库越界被拒。

最后两条尤其重要：它们证明的是**不变量**，不是某个函数的输出。以后改 parser 或检测器，只要这两条还过，就说明“只看 commit、结果可重复”这个承诺没破。

---

## 一句话总结每个文件

| 文件 | 一句话 |
|---|---|
| `types.py` | 定义报告原料的统一形状，出口统一排序，保证可重复 |
| `diff_parser.py` | 按 hunk 声明的行数消费文本行，产出带双行号的 `FileDiff` |
| `detectors.py` | 在变更行上跑正则，删增配对，产出带 `file:line` 的候选事实 |
| `git_diff.py` | 用 list 参数调 git，固定输出格式，把 rev 解析成 SHA 防注入 |
| `extractor.py` | 50 行流水线，把上面四个串成唯一入口 `extract_change_facts` |

哪个函数还想再拆开讲，点名就行——比如 `_pair_changes` 的配对边界、或者 parser 多 hunk 时的游标复位，都可以单独演算。

# 大模型能不能直接读git diff？如何使用这个规则化工具？
能，而且 Phase 1 就会用到——`diff_analyst` 这个节点本来就是让大模型读 diff 的。但**故意不放在 Phase 0 的提取器里**，这是刻意的分层，不是遗漏。

## 架构里谁读 diff

```text
Phase 0（已完成，纯规则）
  git diff 文本 ──parser──► FileDiff ──检测器──► ChangeFacts
                                                    │
Phase 1（要写的）                                   ▼
  diff_analyst = LLM 节点 ── 读 ChangeFacts + 按需读 diff 原文/文件上下文
                                                    │
                                                    ▼
                                          变更摘要、可疑点
```

计划文档 §6.2 写得很明确：`diff_analyst` 用 `git_diff`、`read_file` 这些只读工具，**LLM 只做归纳和补全，不允许编造文件或行号**。

## 为什么非要先规则、后模型

如果让 LLM 直接“看一眼 diff 写总结”，小 PR 也能跑，但会失去四样东西：

**1. 可重复**

同一份 diff，模型两次输出可能不同措辞、不同数量的事实。报告审查要求“同一个 commit 产出同样的结构”，否则评估都没法做。规则层是确定性的，模型只在它上面做“表述”。

**2. 行号可靠性**

模型从 unified diff 里数行号经常数错（`@@ -10,2 +10,2 @@` 后面要自己推）。让 parser 算好行号、模型只引用，`verifier` 才能逐条核对 `file:line` 是否真实存在。

**3. Token 成本**

一个大 PR 的原始 diff 轻松几万 token。规则层先把它压成“3 个文件、2 个配置键、1 个迁移、改了 5 个符号”的结构化事实（通常 1~2k token），模型再决定要不要看细节。省的不只是钱，还有注意力——上下文越长，模型越容易漏掉关键行。

**4. 事实与判断分离**

`ChangeFacts` 里没有一句“这很危险”，只有“timeout 从 10 改成了 20”。危险判断留给 LLM，且每条判断都要挂证据。这样即使模型判断错了，事实层还是干净的，评估时能把“提取错”和“判断错”分开算。

## LLM 实际怎么读 diff

推荐组合，不是二选一：

**第一步：读结构化事实**

把 `ChangeFacts.to_dict()` 塞进 prompt。模型先拿到全局视图：

```json
{
  "files": [{"path": "app/config.py", "status": "modified", "+8/-1"}],
  "config_keys": [{"file": "app/config.py", "key": "timeout",
                   "old_value": "10", "new_value": "20", "line": 11}],
  "migrations": [], "gaps": []
}
```

**第二步：按需拉细节**

模型觉得 `timeout` 这条可疑，再调工具：

```text
git_diff(path="app/config.py", base=..., head=...)  → 该文件的 hunk
read_file(path="app/config.py", start_line=1)       → 被改位置附近的上下文
```

这里有个细节：工具返回的内容也应该由程序**带行号渲染**，而不是把原始 diff 原样丢给模型。比如：

```text
app/config.py 第 10-12 行（modified）
  10   api_key: str = "old"
  11 - timeout: int = 10
  11 + timeout: int = 20
  12   retries: int = 3
```

模型看这种格式，引用行号几乎不会错。

**第三步：大 diff 降级**

超过预算就分批：按文件切、只读被改文件附近、锁文件/生成文件跳过。读不完的部分标“未覆盖”，不允许模型假装看过。计划 §6.2 的“最多读 N 个文件、M 行”就是干这个。

## 一个容易踩的坑

别让模型**自己总结行号再写进报告**。比如 prompt 里写“请说明改动位于第几行”，模型可能给出一个看起来合理但错误的行号。正确做法是：行号只能来自 `change_facts` 或工具返回值，报告生成时做一次引用校验（Phase 3 的 verifier）。这条不变量计划里也写了：**报告中的文件/行号/页码必须可验证，不能编造**。

## 所以落到 Phase 1

`diff_analyst` 的设计大概是：

1. 输入：`ChangeFacts.to_dict()`；
2. 模型任务：写变更摘要、标出需要人看的点，**不新增文件或行号**；
3. 可选：给模型一个 `git_diff` 工具，让它对可疑文件拉细节；
4. 输出：结构化的 `change_summary`，后续和文档检索结果一起进报告。

等真的写 Phase 1 时，我会先把 prompt 结构和工具接口讲清楚，再动代码。要不要现在就把 `ChangeFacts` 渲染成“带行号的文本视图”这个小函数设计出来？它是 LLM 读 diff 的入口，写起来也就二十来行。
