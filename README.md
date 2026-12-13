# arcloom-artifacts

为文档和二进制文件保留不可变版本。需要 Python 3.9+，默认正文、元数据和版本索引保存在一个 SQLite 文件里。假设内核已检出到同级目录。

```shell
python -m pip install ../arcloom .
python -m unittest discover -s tests -v
```

```python
from pathlib import Path
from tempfile import TemporaryDirectory

from arcloom_artifacts import ArtifactStore

with TemporaryDirectory() as folder:
    store = ArtifactStore(Path(folder) / "docs.sqlite", tenant_id="team", actor="author")
    first = store.create("report", "# 报告\n", source="outline")
    second = store.update(first, "# 报告\n增加数据。\n", source="review")
    print(store.diff(first, second))
    third = store.rollback(second, first)
    assert store.read_text(third) == store.read_text(first)
    assert len(store.history("report")) == 3
```

`create` 接收 UTF-8 文本或原始字节。`head` 读取分支当前版本，`read(ref)` 取回指定版本的字节。`read_text` 和 `diff` 适用于 UTF-8 文本。`history` 按版本号列出全部提交，包含作者、来源、运行 ID、时间和父版本。

每次提交都以调用者读到的版本为依据。另一位作者已更新同一分支时抛出 `Conflict`。使用同一个 `operation_id` 和相同内容重试会取回原引用，重复键搭配不同输入会报错。回滚会创建新的提交。

应用根据已认证的身份绑定 `tenant_id` 和 `actor`。文档创建者可以用 `grant("report", "reviewer", "read")`、`grant("report", "editor", "write")` 和 `revoke` 管理授权。授权覆盖整份文档及历史。对数据库文件及存储端的直接访问由部署环境管理。

## 分支与合并

`store.fork(first, "review")` 从指定稿件开分支，`store.update(first, content, branch="review")` 在该分支保存。版号在同一文档内全局递增。`store.merge(current, reviewed)` 以两份固定引用为父版本，推进主线，保留审阅分支。

两边都修改了文本时，按共同祖先做逐行三方合并。修改重叠或两边都改了二进制内容时会抛出 `Conflict`，由调用者核对后用 `resolved=` 提交选定的完整内容。合并与回滚同样检查当前分支版本。

## 正文存储

默认 BLOB 和修订记录在同一个 SQLite 事务中提交。需要分开存储时，新建目录库并传入 `backend=FileBackend(Path("results/blobs"))` 或 `backend=S3Backend(client, "bucket")`。S3 客户端和凭据由调用方管理。目录库绑定后端标识。正文按租户与 SHA-256 去重，读取时重新校验。

`collect_garbage()` 默认只列出当前身份超过一天的未提交上传。确认后可传 `dry_run=False` 清理。写入中断时由预先登记的上传记录追踪残留对象。已提交的历史版本始终保留，保护检查点和分支引用。外部存储写入期间持有目录库写事务，适用于单机低并发场景。

## 文档 Agent 与检查点

应用绑定调用者身份，`store_plugin(store)` 提供 `artifacts.store@1` 服务。独立入口 `arcloom.plugins` 下的 `artifact-writer` 注册 `save_markdown` 工具，接收 `artifact_id`、`base_version`、`content`。新文档使用版本 0，后续必须给出读到的版本号。写入返回包含租户、文档 ID、版本号与摘要的引用。冲突返回 `artifact_conflict`，读写受限或版本缺失返回 `artifact_unavailable`，格式不符返回 `artifact_type_mismatch`。

在当前目录安装同级仓库的依赖后执行。每条命令会启动一个新进程。示例使用固定的模拟输入。重新开始时用 `--directory` 指定一个新的目录。

```shell
python -m pip install ../arcloom ../arcloom-durable ".[durable]"
python examples/document_agent.py start
python examples/document_agent.py data
python examples/document_agent.py conclusion
python examples/document_agent.py approve
python examples/document_agent.py history
```

前三步保存三版正文，第四步确认 v3 并清空当前检查点。最后一步仍能读取三份稿件。`Workflow(checkpoint_types=CHECKPOINT_TYPES)` 让持久化组件识别 `ArtifactRef`。检查点通过固定引用恢复上次内容。若编辑者已经推进主线，新写入会收到冲突，可由应用选择重新读取或从原稿开分支。

[完整示例](examples/document_agent.py)使用 `ToolInvocation.operation_id` 处理写入重试。在文档已提交、工具回执尚未记录时，使用相同操作键和相同内容会返回原来的引用。仅对具备这种幂等性的工具声明 `repeatable_tools`。传入的事件载荷和任务仍可能包含用户输入，应用应按自己的数据保留策略保存。
