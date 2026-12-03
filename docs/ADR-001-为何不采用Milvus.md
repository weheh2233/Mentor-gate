# ADR-001：向量检索选型 —— 为什么不用 Milvus

- **状态**：已否决
- **日期**：2026-12-03
- **决策者**：用户
- **相关**：Phase C（indexer）、Phase D（hybrid retrieval）

## 背景

Phase C 需要为 RAG 提供 dense + lexical 混合检索，候选方案有两个：

1. **PostgreSQL + pgvector + PG 全文检索**，在 SQL 中手写 RRF 融合；
2. **Milvus 2.5+**，内置 BM25、`hybrid_search`（RRF）和 `chinese/jieba` analyzer。

## 决策

采用方案 1：**PostgreSQL + pgvector**，不引入 Milvus。

## 理由

1. **规模匹配**：本项目文档量为万级 chunk。pgvector 的 HNSW 在此量级是毫秒级；Milvus 的性能优势要到百万/千万级才显现。
2. **同引擎融合**：权限/元数据过滤与向量排序可以在**一条 SQL、一个事务**内完成，避免“Milvus 标量过滤 → 跨系统回查 → 二次校验”的链路。
3. **一致性简单**：文档状态、chunk、向量同库同事务，不存在双写与补偿；删除文档天然级联。
4. **运维成本低**：少一套 etcd + MinIO + Milvus 集群、一套备份与监控。
5. **收益不抵成本**：为“开箱即用的 hybrid”引入一套分布式基础设施，对当前规模不划算。

## 代价与限制

- hybrid 需要手写 RRF，lexical 需要应用层 jieba 分词；
- 向量检索规模上限低于 Milvus；
- 复杂的多路向量/稀疏向量能力不如专用向量库。

## 何时重新评估

- chunk 达到百万级，或检索 QPS 显著上升；
- 需要多向量字段、原生稀疏向量等高级能力；
- 团队已有 Milvus 运维经验，新增组件边际成本很低。

## 对 Phase C 的影响

回到原方案：

- 应用层 jieba 分词写入 `search_text`；
- `search_tsv` 由 `to_tsvector('simple', search_text)` 生成列维护；
- GIN 索引；embedding 缓存（key = `sha256(model + "\n" + embedding_input)`）；
- Phase D 用 SQL 手写 RRF 融合 dense + lexical。

## 面试叙事

“评估过 Milvus 2.5 的内置 BM25 和 hybrid_search，但当前数据规模下，PG 把权限过滤和向量排序放在同一引擎、同一事务里，工程复杂度和一致性成本更低。选型不是越大越好，而是更合适越好。”