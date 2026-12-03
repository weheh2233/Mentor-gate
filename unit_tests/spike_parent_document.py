"""父子块（small-to-big）最小验证脚本（直接运行，不是 pytest 用例）。

目的：用 LangChain 的 ParentDocumentRetriever 跑通"子块检索、父块返回"，
亲眼看两件事：

1. 入库后，向量库里存的是小片段（子块），docstore 里存的是大段落（父块）；
2. 查询时向量只和子块比相似度，但 retriever 返回的是命中子块所属的父块。

对照阅读：app/rag/chunker.py 与 app/rag/retrieval.py（手写版把这两步拆开自己做），
以及 docs/多Agent未来改造计划.md 8.7。

运行：.venv/Scripts/python.exe unit_tests/spike_parent_document.py
依赖：langchain-classic（LangChain 1.x 把 ParentDocumentRetriever 拆到了这个包）。
"""

from __future__ import annotations

import sys
from pathlib import Path

# 直接运行本脚本时 sys.path[0] 是 unit_tests/，把项目根目录补进来才能 import app。
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from langchain_classic.retrievers import ParentDocumentRetriever
from langchain_core.documents import Document
from langchain_core.stores import InMemoryStore
from langchain_core.vectorstores import InMemoryVectorStore
from langchain_text_splitters import RecursiveCharacterTextSplitter

from app.embeddings import get_embeddings

# 一段带标题的假文档：模拟培训手册。
# 真实项目里它来自 MinerU 解析 + 结构感知切块，这里只为跑通机制。
SAMPLE_TEXT = """# 员工培训手册

## 第一章 账号与登录

新员工入职后，由管理员在系统中创建账号，并将初始密码通过企业微信发送。
首次登录时必须修改初始密码，密码长度不少于八位，并且必须同时包含字母和数字。
系统会记录最近五次的登录设备，发现陌生设备登录时请在安全中心一键下线。

如果忘记密码，可以点击登录页的“忘记密码”链接，通过手机验证码重置密码。
连续五次输错密码，账号会被锁定三十分钟；锁定期间请联系管理员手动解锁。

## 第二章 请假流程

请假需要提前在 OA 系统提交申请：三天以内由直属主管审批，
三天以上还需要部门负责人审批。病假必须上传医院开具的证明材料。
紧急情况下可以先电话报备主管，事后在 OA 中补交申请并说明原因。
"""


def main() -> None:
    document = Document(page_content=SAMPLE_TEXT, metadata={"source": "培训手册.md"})

    # --- 1. 两个切分器 ---
    # 父块切分器：粗粒度。真实项目里这里应换成按标题层级的结构感知切块
    # （也就是 chunker.py 里待实现的那套），demo 用固定长度示意即可。
    parent_splitter = RecursiveCharacterTextSplitter(chunk_size=256, chunk_overlap=0)
    # 子块切分器：细粒度，负责“检索准”。overlap 让相邻子块共享一小段，避免答案被切断。
    child_splitter = RecursiveCharacterTextSplitter(chunk_size=100, chunk_overlap=20)

    # --- 2. 两个存储 ---
    # 向量库只收子块的 embedding。这里是内存版；生产版换成 PG 向量库即可。
    vectorstore = InMemoryVectorStore(embedding=get_embeddings())
    # docstore 只按 id 存父块原文，不做向量计算。
    docstore = InMemoryStore()

    # --- 3. 组装检索器 ---
    retriever = ParentDocumentRetriever(
        vectorstore=vectorstore,
        docstore=docstore,
        child_splitter=child_splitter,
        parent_splitter=parent_splitter,
    )

    # --- 4. 入库 ---
    # 这一步内部做了两件事：父块写 docstore；子块写向量库，并给每条子块
    # 打上 doc_id 元数据，指向它所属的父块。
    retriever.add_documents([document])

    # 观察存储构成：向量库里是子块，docstore 里是父块。
    print(f"[入库后] 向量库(子块) {len(vectorstore.store)} 条 | docstore(父块) {len(docstore.store)} 条")
    # 注意：InMemoryVectorStore.store 的 value 是 {id, vector, text, metadata} 字典，
    # 不是 Document 对象；换成 PG 向量库后要改用 SQL 查看，不能用这个属性。
    for stored in vectorstore.store.values():
        doc_id = (stored["metadata"].get("doc_id") or "")[:8]
        print(f"  子块长度={len(stored['text']):>3}  doc_id={doc_id}...  内容={stored['text'][:30]!r}")

    # --- 5. 检索 ---
    # 向量只和子块算相似度；命中的子块再按 doc_id 找回父块返回。
    # 因此返回条数 ≤ 命中的父块数，且内容长度接近父块而不是子块。
    query = "忘记密码怎么办？"
    results = retriever.invoke(query)
    print(f"\n[查询] {query} -> 返回 {len(results)} 条父块")
    for r in results:
        print(f"  返回长度={len(r.page_content)}  内容={r.page_content[:60]!r}...")


if __name__ == "__main__":
    main()