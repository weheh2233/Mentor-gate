# RAG 父子块切分技术详解

> 本文主体是**切块技术**：怎么从解析结果得到父块、子块、标题路径和定位信息。
> 数据库只作为存储载体，检索只作为下游消费方，放在后半部分。

## 0. 先看四种切块策略

| 策略 | 做法 | 优点 | 缺点 | 适合 |
|---|---|---|---|---|
| 固定长度 | 每 500 字切一刀 | 实现最简单 | 切断句子、标题、表格；无结构 | 纯文本、快速原型 |
| 递归字符 | 按段落/句子递归切 | 不切断句子 | 不理解标题层级；父块/子块无区分 | 一般文档 |
| 语义切块 | 相邻句子向量相似度低处切 | 主题边界更自然 | 成本高、不稳定、难调试 | 长文、研究场景 |
| **结构感知 + 父子块** | 按标题树切父块，父块内切子块 | 主题连贯、检索准、上下文完整 | 实现复杂、要处理边界情况 | 教材、手册、规范 |

本项目选第四种。原因：培训手册、教材、课件天然有标题层级；父块给上下文，子块给检索精度。

## 1. 输入：解析后的 blocks

MinerU `middle_json`：(数据仅做模拟)
```json
    {
  "metadata": { "document": { "page_count": 2 } },
  "pages": [
    {
      "page_idx": 0,
      "blocks": [
        {
          "type": "doc_title", "index": 0,
          "bbox": [0.1, 0.08, 0.9, 0.15], "level": 1,
          "content": [{ "type": "text", "content": "培训手册" }]
        },
        {
          "type": "paragraph_title", "index": 1,
          "bbox": [0.1, 0.2, 0.9, 0.25], "level": 2,
          "content": [{ "type": "text", "content": "2.3 数据库" }]
        },
        {
          "type": "text", "index": 2,
          "bbox": [0.1, 0.3, 0.9, 0.4],
          "content": [
            { "type": "text", "content": "超时上限 " },
            { "type": "equation_inline", "content": "T_{max}" },
            { "type": "text", "content": " 默认 30 秒。" }
          ]
        }
      ]
    }
  ]
}


```


```
metadata.document.page_count
pages[]:
  page_idx
  blocks[]:
    type: doc_title | paragraph_title | text | table | image
    index
    bbox: [x0, y0, x1, y1]   # 归一化 0~1
    content: span 列表
    level: 标题层级（标题块）
```

`content` 的 span：

```json
[
  {"type": "text", "content": "1. "},
  {"type": "equation_inline", "content": "\\lim_{x \\to 0} ..."},
  {"type": "text", "content": " 答案:0"}
]
```

切块前先做规范化：

1. **按 `page_idx`、`index` 排序**，保证阅读顺序；
2. **拼接 span**：`text` 原样；`equation_inline` 用 `$...$` 包裹；`image_body` 暂时留空；
3. **过滤页眉页脚**：同一页重复出现的短文本、纯页码，可按规则丢弃；
4. **统一块类型**：`doc_title/paragraph_title` → heading；`text` → text；`table` → table；`image` → image。

规范化后的内部结构：

```
ParsedBlock:
  type: heading | text | table | image
  text: str
  page: int          # 1-based
  bbox: [x0,y0,x1,y1] | None
  level: int | None  # 标题层级
  heading_path: list[str]  # 扫描时生成
  is_list: bool
  is_code: bool
```

## 2. 标题树与 heading_path

### 2.1 标题栈算法

维护一个栈，遇到标题就更新：

```
stack = []

for block in blocks:
    if block.type == heading:
        while stack and stack[-1].level >= block.level:
            stack.pop()
        stack.append(block)
        block.heading_path = [h.text for h in stack]
    else:
        block.heading_path = [h.text for h in stack]
```

示例：

```
doc_title        《培训手册》              level=1
  → stack: ["《培训手册》"]

paragraph_title  第2章 系统配置            level=2
  → stack: ["《培训手册》", "第2章 系统配置"]

paragraph_title  2.3 数据库                level=3
  → stack: [..., "2.3 数据库"]

paragraph_title  2.3.1 连接字符串          level=4
  → stack: [..., "2.3.1 连接字符串"]

text             连接字符串格式：...        heading_path = 当前栈
```

### 2.2 细节

- **层级跳跃**（h1 直接到 h3）：允许；栈里只放实际出现的标题。
- **重复标题**：同一路径下同名标题可保留，靠 `page` 区分。
- **没有 doc_title**：栈从第一个标题开始；`heading_path` 可能只有一两个元素。
- **纯文本无标题**：所有 block 的 `heading_path=[]`，父块改用固定 token 窗口。
- **heading_path 的用途**：
  1. 父块/子块的检索前缀（embedding 和 `search_text` 都可带标题）；
  2. 引用展示：`第2章 系统配置 > 2.3 数据库 > 2.3.1 连接字符串`；
  3. 调试：能看出一个块属于哪一节。

### 2.3 标题文本清洗

- 去掉编号前后多余空格；
- 保留编号（`2.3.1`），它本身是强检索锚点；
- 合并断行：`2.3\n数据库` → `2.3 数据库`。

### 2.4 标题栈的边界情况

**层级跳跃**：h1 直接到 h3，栈里只放实际出现的标题：

```
stack = ["第1章"] → 遇到 level=3 → stack = ["第1章", "1.2.1 xxx"]
```

不要凭空补一个 "1.2"；引用时展示 `第1章 > 1.2.1 xxx` 即可。

**同级重复标题**：不同页出现同名的「注意事项」：

- 栈仍然正常压入/弹出；
- 引用时靠 `page` 区分；
- 如果同一页重复，保留，但在 `heading_path` 里加序号（`注意事项 (2)`）避免混淆。

**只有 doc_title、没有章节标题**：

- `doc_title` 是栈底；
- 所有正文的 `heading_path` 只有文档名；
- 父块会很大，直接走 3.6 的 token 窗口兜底。

**标题没有正文**：

- 遇到下一个标题时，这个父块为空；
- 第一版直接丢弃空父块，不要让空块进库。

**标题文本本身就是正文**（有些 PDF 把标题识别成 `text`）：

- 无法进入标题栈；
- 该文档按"无标题"处理，用 token 窗口切父块；
- 这是解析质量问题，不要用字符串猜测硬补。

## 3. 父块切分

### 3.1 父块的目标

一个父块应该满足：

1. **主题集中**：一个人愿意一次读完；
2. **大小可控**：通常 800~1500 token；
3. **不跨上级标题**：不能把第2章和第3章拼在一起；
4. **内容完整**：不能把「连接字符串」和「连接池」硬拆开。

### 3.2 三种边界策略

| 策略 | 做法 | 问题 |
|---|---|---|
| 固定层级 | 所有 `level=3` 标题处切 | 有的节 200 字，有的 6000 字 |
| 固定 token 窗口 | 每 1500 token 切 | 会把一个主题从中间切断，标题路径变乱 |
| **层级 + 长度上下限** | 先按层级切，再按长度拆分/合并 | 需要调参，但效果最好 |

第一版选第三种，但**先只做"固定层级 + 超长拆分"**，小父块合并后续再加。

### 3.3 第一版算法

参数：

```
parent_level = 3
max_parent_tokens = 1500
```

一遍扫描：

```
current_parent = None

for block in blocks:
    if block.type == heading:
        # 1. 到达父级或更高级标题 → 关闭当前父块，开新父块
        if block.level <= parent_level:
            close(current_parent)
            current_parent = new_parent(block.heading_path)

        # 2. 当前父块已超长 → 在下一级标题处拆
        elif current_parent.token_count > max_parent_tokens:
            close(current_parent)
            current_parent = new_parent(block.heading_path)

    add_to_parent(current_parent, block)

    # 3. 加入正文后仍超长 → 在最近段落边界拆
    if current_parent.token_count > max_parent_tokens and block.type != heading:
        split_at_last_paragraph(current_parent)

close(current_parent)
```

关键点：

- **父块内容直接来自 blocks**，不要用子块拼接（子块有 overlap，会重复）；
- 父块可以跨页，记录 `page_start/page_end`；
- 拆分后每个父块都保留当前 `heading_path`；
- 如果一级父块内只有一个超长段落，按句子继续拆。

### 3.4 父块元数据

```
chunk_kind = "parent"
content = 该节原始文本
heading_path = 节标题路径
page_start / page_end
token_count
content_hash
chunk_index
version
scope / owner_id
embedding = NULL
```

### 3.5 父块边界细节

- **父块之间不重叠**：父块是章节，重叠会造成检索重复；
- **父块级别可配置**：手册用 3，教材可能用 2，规范文档可能用 4；
- **同级标题过多**：如果 `level=3` 下面有 50 个 `level=4` 小节，父块会很大 → 触发超长拆分；
- **标题层级很浅**：只有 `level=1`，父块会巨大 → 直接走 token 窗口；
- **表格特别大**：表格可以单独成为一个父块，避免把周围正文挤掉。

### 3.6 父块算法细节

完整伪代码：

```
def split_parents(blocks, parent_level=3, max_tokens=1500):
    parents = []
    current = None

    for block in blocks:
        if block.type == "heading":
            if block.level <= parent_level:
                # 到达父级标题：关闭旧父块，开新父块
                flush(current, parents)
                current = new_parent(block)

            elif current is not None and current.tokens > max_tokens:
                # 父块已经超长：在当前这个下级标题处拆开
                flush(current, parents)
                current = new_parent(block, heading_path=block.heading_path)

        current.add(block)

        if current.tokens > max_tokens and block.type != "heading":
            # 正文导致超长：在最近段落边界拆
            split_at_paragraph(current, max_tokens, parents)

    flush(current, parents)
    return parents
```

**超长段落**：

1. 先找最近的句子边界（`。！？；`）；
2. 找不到（一个几千字的句子）→ 按 token 硬切；
3. 硬切时在 `meta` 标记 `forced_split=true`，方便排查。

**表格单独成父块**：

- 表格 token 数超过 `0.6 * max_parent_tokens` → 独立父块；
- 表格前后没有正文、只有标题 → 独立父块；
- 小表格留在当前父块里。

**父块内容**：

- 父块 `content` = 标题行 + 该节正文；
- 子块 `content` 不重复父块标题，标题通过 `heading_path` 携带；
- embedding 时把 `heading_path` 拼在正文前，提高"数据库配置"这类标题词的召回。

**拆分后的父块**：

- 每个父块都保留当前 `heading_path`；
- `meta = {"part": 1, "of": 3}` 记录是同节拆出的第几段；
- `page_start/page_end` 分别记录。

**没有标题的文档**：

- 按 1500 token 窗口切父块，父块之间不重叠；
- `heading_path=[]`；
- 窗口边界尽量落在句子边界。

## 4. 子块切分

### 4.1 长度单位

三种选择：

| 单位 | 做法 | 问题 |
|---|---|---|
| 字符 | `len(text)` | 中文/英文/代码差异大 |
| jieba 词数 | `len(jieba.lcut(text))` | 词数不等于模型 token |
| 模型 token | `tiktoken` 或模型 tokenizer | 最接近预算，但中文分词仍是近似 |

第一版用 **tiktoken 估算 + 存 `token_count`**；`search_text` 的 FTS 用 jieba。两者用途不同，不要混。

### 4.2 子块目标

```
child_tokens = 400
child_overlap = 50
```

为什么 400：

- 太小（<200）：上下文不足，召回噪声大；
- 太大（>800）：一个块混多个主题，向量被平均；
- 400 左右在中文教材/手册上是比较稳的折中。

为什么 overlap 50：

- 防止句子/条件被切断；
- 不要把 overlap 设太大（>100），否则重复内容多、检索去重麻烦。

### 4.3 子块算法

```
for parent in parents:
    blocks = parent.blocks
    buffer = []
    buffer_tokens = 0

    for block in blocks:
        # 表格/代码块尽量整体保留
        if block.type in ("table", "code") and block.tokens <= child_tokens:
            flush(buffer)
            emit_child(block)
            continue

        # 加入 block 会超长 → 先在句子边界 flush
        if buffer_tokens + block.tokens > child_tokens:
            flush(buffer)
            buffer = take_overlap(buffer, child_overlap)

        buffer.append(block)
        buffer_tokens += block.tokens

    flush(buffer)
```

`flush` 的规则：

1. 在句子边界（`。！？；\n`）结束，避免半句话；
2. 不跨父块；
3. 不跨页（到页边界强制 flush）；
4. `overlap` 从上一个子块尾部取，不能跨页/跨父块；
5. 空块丢弃；
6. 单块超过 `child_tokens` 时，按句子递归拆；表格不拆。

### 4.4 子块元数据

```
chunk_kind = "child"
content = 子块文本
parent_chunk_id = 父块 id
heading_path = 块自己的标题路径（可能比父块更深）
page = 子块起始页（1-based）
bbox = 子块在该页的 bbox 并集
token_count
content_hash
meta.parent_offset = [start, end]   # 在父块文本中的字符偏移
meta.page_end = 子块结束页（跨页时记录）
search_text = jieba 分词（标题 + 正文）
fts = to_tsvector('simple', search_text)
embedding = 向量
```

### 4.5 子块不跨页

为什么强制不跨页：

- `page` 是引用准确性的基础；
- PDF 的 bbox 只在单页有意义；
- 跨页子块的页码只能二选一，引用会错。

代价：页末可能产生很小的子块。处理方式：

- 小于 100 token 的页末块，可以和同页上一块合并；
- 仍不够就保留，检索时由父块补上下文。

### 4.6 子块与父块的偏移

`parent_offset` 是子块在**父块纯文本**中的字符区间：

```
parent_text = "2.3 数据库\n连接字符串格式...\n超时默认 30 秒..."
child_text  = "超时默认 30 秒..."
parent_offset = [start, end]
```

用途：检索命中子块后，围绕 `[start-300token, end+300token]` 截父块，而不是从父块开头截。

### 4.7 表格细节

**规范化**：把 MinerU 的表格块转成 Markdown：

```markdown
| 参数 | 默认值 | 说明 |
|---|---|---|
| timeout | 30s | 连接超时 |
| pool_size | 10 | 连接池大小 |
```

规则：

1. **表头必须保留**，表格的检索价值主要来自表头；
2. **不要跨行切断**：一行是一个语义单元；
3. 表格 caption/上方标题跟表格放在同一个子块；
4. 表格 <= `2 * child_tokens` → 整表一个子块；
5. 超大表格按行拆，每段重复表头，并在 `meta` 标记 `table_part=n`；
6. 表格占父块 60% 以上 → 表格单独成父块；
7. `meta` 记录 `{"table": true, "rows": N, "cols": M}`。

**检索**：表格子块的 `search_text` 要包含表头 + 单元格文本；embedding 用 caption + 表头 + 前若干行，避免几千行把向量稀释。

### 4.8 代码细节

- 检测围栏 ``` 或 block 类型；
- **保留缩进和换行**，不要做中文分词清洗；
- 代码块 <= `1.5 * child_tokens` → 整块保留；
- 超长代码按空行/函数边界拆，每段重复语言标记；
- `search_text` 额外加入原始代码 token（函数名、变量名），不要只依赖 jieba；
- `meta` 记录 `{"code": true, "language": "python"}`；
- **不执行、不校验代码**，只做文本切分。

### 4.9 图片与公式

**图片**：

- MinerU 的 image block 带 bbox，可能带 caption 或 OCR 文本；
- 有 OCR 文本 → 当作文本子块，`meta.image=true`；
- 只有 caption → 存储 caption 子块，`meta.image=true`；
- 既无文本也无 caption → 不参与向量检索，只在父块里保留一个"第X页有图"的占位；
- 第一版不保存图片二进制，只存 bbox 和 caption；后续需要图文混排再扩展；
- `meta` 记录 `{"image": true, "page": N, "bbox": [...]}`。

**公式**：

- 行内公式留在正文里，用 `$...$`；
- 独立公式块作为一个子块，保留 LaTeX 原文；
- 不把公式从中间切断；
- `meta` 记录 `{"formula": true}`。

### 4.10 Overlap 的具体实现

```
目标 overlap = 50 token
```

步骤：

1. 上一个子块 flush 后，从尾部取约 50 token；
2. 向前对齐到最近的句子边界，避免从半句话开始；
3. 把这段文本作为下一个子块的开头；
4. 如果上一个子块在页边界结束，**不跨页取 overlap**；
5. 表格、代码块不参与 overlap；
6. 如果 overlap 后新子块超过 `child_tokens * 1.2`，缩短 overlap 或直接不加重叠。

注意：

- overlap 会让同一句话出现在两个子块里，这是**有意为之**；
- `content_hash` 因此不同，不要用 hash 去重掉重叠块；
- 检索时按 chunk id 去重，不按文本去重。

### 4.11 页末小块合并

页边界强制切块会产生很小的子块，处理规则：

1. 子块 < 100 token 且位于页末；
2. 尝试和**同一页**的上一子块合并；
3. 合并后 <= `1.2 * child_tokens` → 合并，bbox 取并集；
4. 合并会跨页 → 不合并；
5. 仍太小 → 保留，父块会在检索时补上下文。

不要为了合并而跨页，页码准确性优先。

### 4.12 跨页表格

两种解析情况：

**情况 A：一个 table block 跨页**

- 保留为一个子块；
- `page` = 起始页；
- `meta.page_end` = 结束页；
- `meta.bbox_pages` 记录每页 bbox；
- 引用时标"表格跨页"。

**情况 B：MinerU 按页拆成多个 table block**

- 第一版不自动合并；
- 每个表格块独立成子块；
- 如果 caption 重复，`meta.cross_page=true`，方便后续合并；
- 不切断任何一行。

### 4.13 列表与页眉页脚

**列表**：

- 引导句 + 前几项尽量放同一个子块；
- 长列表按项分组，保留编号；
- 每组开头重复引导句（如"配置项包括："）；
- `meta.list=true`。

**页眉页脚**：

- 同一位置、跨页重复出现的短文本 → 页眉/页脚，切块前过滤；
- 纯页码（`- 12 -`、`第 12 页`）过滤；
- 脚注：跟随所在页正文；太短就并入同一页的相邻子块，不要单独成块。

### 4.14 去重

- 子块 `content_hash = sha256(text)`；
- 同一文档内重复内容只保留一份；
- 跨文档重复不删除，但可以在检索时按 hash 去重；
- overlap 产生的重复不要用 hash 去重，否则会破坏上下文。

## 5. 存储承载（只列关键点）

父子块最终落在 `document_chunks`：

| 字段 | 父块 | 子块 |
|---|---|---|
| `chunk_kind` | `parent` | `child` |
| `embedding` | `NULL` | 向量 |
| `parent_chunk_id` | `NULL` | 父块 id |
| `heading_path` | 节路径 | 块路径 |
| `page` | 起始页 | 精确页码 |
| `meta.page_start/page_end` | 有 | 无 |
| `meta.parent_offset` | 无 | 有 |
| `content_hash` | 有 | 有 |
| `search_text/fts` | 可选 | 必需 |
| `token_count` | 有 | 有 |

数据库细节不展开；切块产出的字段以上表为准。

## 6. 检索时怎么用父子块

```
query
 ├─ dense：向量 top 50 子块
 └─ lexical：jieba + tsvector top 50 子块
        ↓
     RRF 融合 → top 20 子块
        ↓
     按 parent_chunk_id 分组，父块去重
        ↓
     按 token 预算取父块/截断
        ↓
     Mentor
```

### 6.1 RRF

```
score = Σ 1 / (60 + rank)
```

只比排名，不比原始分数。

### 6.2 父块扩展与截断

- 同一父块被多个子块命中 → 只返回一次；
- 父块全量放得下 → 全量；
- 放不下 → 围绕命中子块的 `parent_offset` 取窗口：

```
[start - 300token, end + 300token]
再和父块边界取交集
```

- 标记 `truncated=true`；
- 至少保留 1 个父块；放不下就只返回最佳子块。

### 6.3 没有父块

纯文本无标题：

- 返回命中子块；
- 加上同文档、同版本的前后相邻子块；
- 受同一个 token 预算限制。

## 7. 参数与调优

### 7.1 第一版参数

| 参数 | 值 |
|---|---|
| `parent_level` | 3 |
| `max_parent_tokens` | 1500 |
| `min_parent_tokens` | 第一版不合并 |
| `child_tokens` | 400 |
| `child_overlap` | 50 |
| `dense_top_k` | 50 |
| `lexical_top_k` | 50 |
| `rrf_k` | 60 |
| `top_children` | 20 |
| `max_context_tokens` | 3500 |
| `max_parents` | 8 |
| `truncate_window_tokens` | ±300 |

### 7.2 怎么调

不要凭感觉调，建 20~50 条 golden set：

- 问题 → 期望的 `source/page/heading_path`；
- 指标：recall@5、MRR、nDCG@10、引用准确率、回答忠实度；
- 每次只改一个参数，记录前后指标。

### 7.3 常见症状

| 症状 | 可能原因 | 调整 |
|---|---|---|
| 召回不到 | 子块太大/太小、标题没进 embedding | 调 child_tokens；embedding 加 heading_path 前缀 |
| 回答缺上下文 | 父块太小或没扩展 | 提高 parent 大小/检查 parent_chunk_id |
| 引用页码错 | 子块跨页 | 强制页边界切 |
| 重复内容多 | overlap 太大/父块重叠 | 降低 overlap；父块不重叠 |
| 表格答错 | 表格被切断 | 表格整块保留 |

## 8. 实现清单与单测

### 8.1 函数拆分

```
flatten_blocks(parsed_document) -> list[ParsedBlock]
build_heading_paths(blocks) -> list[ParsedBlock]
split_parents(blocks, parent_level, max_tokens) -> list[ParentChunk]
split_children(parent, child_tokens, overlap) -> list[ChildChunk]
attach_offsets(parent, children) -> list[ChildChunk]
chunk_document(parsed) -> list[Chunk]
```

### 8.2 单测

1. 标题栈：h1→h3 跳跃、重复标题、无标题；
2. 父块边界：不跨上级标题；超长在下一级标题/段落处拆；
3. 子块：不跨父块、不跨页；表格不被切断；
4. overlap：尾部 50 token，不跨页/父块；
5. 偏移：`parent_text[start:end]` 能对上子块文本；
6. 去重：同内容只留一份；
7. token 计数：同一文本多次计算结果一致。

### 8.3 调试

- 把 chunks 导出 JSON，人工抽查 10 个父块/子块；
- 打印每个父块的标题路径、页范围、token 数；
- 用 golden set 看命中与引用。

## 9. 第一版不做

- 语义切块；
- 小父块合并；
- reranker / cross-encoder；
- MMR 多样性；
- 多查询改写。

这些留到后续 Phase。

## 10. 一句话总结

**父块负责"读得懂"，子块负责"搜得准"；标题树定父块，长度上下限定边界，页边界定子块，偏移量定截断。**