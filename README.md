# arcloom-artifacts

为文档和二进制产物保存不可变版本、访问范围和内容摘要。

**Python 3.9+** · [版本 0.1.5](pyproject.toml) · [源码](src/) · [ArcLoom 内核](https://github.com/ArcLoomHQ/arcloom) · [Apache-2.0](LICENSE)

## 安装

在 [ArcLoomHQ](https://github.com/ArcLoomHQ) 下检出以下依赖仓库，与本仓库放在同一级目录。安装命令包含下方示例和测试所需的本地组件。

[arcloom](https://github.com/ArcLoomHQ/arcloom)、[arcloom-durable](https://github.com/ArcLoomHQ/arcloom-durable)

激活虚拟环境，在本仓库根目录执行。

```shell
python -m pip install ../arcloom ../arcloom-durable .
```

## 快速开始

用版本引用精确读回一次提交。将以下代码保存到临时目录下的 `demo.py`，用当前环境执行 `python demo.py`。

```python
from pathlib import Path
from tempfile import TemporaryDirectory
from arcloom_artifacts import ArtifactStore

with TemporaryDirectory() as folder:
    store = ArtifactStore(Path(folder) / "demo.sqlite", tenant_id="lab", actor="alice")
    ref = store.create("draft", "first")
    print(ref.version, store.read_text(ref))
```

预期输出

```text
1 first
```

## 使用说明

### 分页草稿与人工审阅

[Manuscript](src/arcloom_artifacts/workspace.py) 接收草稿、待保存的页、幂等索引回调和流程版本。每页在独立草稿分支保存，暂停时保留页码和版本。document.review 事件必须携带正确的 version、sha256 与 decision，可选择 edit、reject、approve。编辑后须重新确认，发布事务会再次核对草稿分支是否移动。索引写入抛出 OSError 时，以 index.retry 唤醒，仅重做这一项。调用方必须在交给宿主之前验证审批人的身份和权限。见[完整回归](tests/test_manuscript.py)。

### 传输大对象

[分片接口](src/arcloom_artifacts/multipart.py) 使用应用已经配置好的 S3Backend。`begin(backend, key, file)` 为唯一的目标键创建 Ticket。将它存入受保护的任务记录。`resume(backend, ticket, file)` 重查本地摘要、列出服务端已有分片，只复用匹配分片，完成后流式核对全文。若完成回执丢失，先调用 verify 核对目标内容。明确丢弃时可调用 abort。使用不同的桶或命名空间、本地文件发生变化时会拒绝继续。这里是独立的对象传输接口，文档分支的发布仍应使用 ArtifactStore。已用本机 MinIO 测试 8 MiB 传输中断和恢复，云服务权限与成本需另验。

### 工作稿、交付与补偿

`Draft.start(store, base, "work")` 创建独立分支。将每次写入的版本引用和稳定 operation 一起保存，重启后按相同分支重建 Draft。edit 仅替换唯一 Markdown ATX 标题下、下一个标题前的正文，不解析 Word、表格或嵌套块。publish 要求已审核版本仍是草稿头，并用原主线版本做乐观并发校验。compensate 追加恢复版本。完整对照见 [工作区测试](tests/test_workspace.py)。

为文档和二进制文件保留不可变版本。需要 Python 3.9+，默认正文、元数据和版本索引保存在一个 SQLite 文件里。假设内核已检出到同级目录。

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

### 分支与合并

`store.fork(first, "review")` 从指定稿件开分支，`store.update(first, content, branch="review")` 在该分支保存。版号在同一文档内全局递增。`store.merge(current, reviewed)` 以两份固定引用为父版本，推进主线，保留审阅分支。

两边都修改了文本时，按共同祖先做逐行三方合并。修改重叠或两边都改了二进制内容时会抛出 `Conflict`，由调用者核对后用 `resolved=` 提交选定的完整内容。合并与回滚同样检查当前分支版本。

### 正文存储

默认 BLOB 和修订记录在同一个 SQLite 事务中提交。需要分开存储时，新建目录库并传入 `backend=FileBackend(Path("results/blobs"))` 或 `backend=S3Backend(client, "bucket")`。S3 客户端和凭据由调用方管理。目录库绑定后端标识。正文按租户与 SHA-256 去重，读取时重新校验。

`collect_garbage()` 默认只列出当前身份超过一天的未提交上传。确认后可传 `dry_run=False` 清理。写入中断时由预先登记的上传记录追踪残留对象。已提交的历史版本始终保留，保护检查点和分支引用。外部存储写入期间持有目录库写事务，适用于单机低并发场景。

### 文档 Agent 与检查点

应用绑定调用者身份，`store_plugin(store)` 提供 `artifacts.store@1` 服务。独立入口 `arcloom.plugins` 下的 `artifact-writer` 注册 `save_markdown` 工具，接收 `artifact_id`、`base_version`、`content`。新文档使用版本 0，后续必须给出读到的版本号。写入返回包含租户、文档 ID、版本号与摘要的引用。冲突返回 `artifact_conflict`，读写受限或版本缺失返回 `artifact_unavailable`，格式不符返回 `artifact_type_mismatch`。

在当前目录安装同级仓库的依赖后执行。每条命令会启动一个新进程。示例使用固定的模拟输入。重新开始时用 `--directory` 指定一个新的目录。

```shell
python examples/document_agent.py start
python examples/document_agent.py data
python examples/document_agent.py conclusion
python examples/document_agent.py approve
python examples/document_agent.py history
```

前三步保存三版正文，第四步确认 v3 并清空当前检查点。最后一步仍能读取三份稿件。`Workflow(checkpoint_types=CHECKPOINT_TYPES)` 让持久化组件识别 `ArtifactRef`。检查点通过固定引用恢复上次内容。若编辑者已经推进主线，新写入会收到冲突，可由应用选择重新读取或从原稿开分支。

[完整示例](examples/document_agent.py)使用 `ToolInvocation.operation_id` 处理写入重试。在文档已提交、工具回执尚未记录时，使用相同操作键和相同内容会返回原来的引用。仅对具备这种幂等性的工具声明 `repeatable_tools`。传入的事件载荷和任务仍可能包含用户输入，应用应按自己的数据保留策略保存。

`draft.edit_cell(head, "# 汇总", "运费", "金额", "12", operation="rev2")` 按章节、首列键和列标题更新一个 Markdown 表格单元。保留其他单元、引用和原始换行。每节只处理一个带外侧竖线的普通文本表格。重复行键、转义竖线、行内代码和陈旧版本需先人工处理。发生冲突时按返回的单元地址复查最新版本。

## 测试与验证

在仓库根目录运行[测试用例](tests/)。

```shell
python -m unittest discover -s tests -v
```

上面的快速示例和回归测试不需要远程模型凭据。提交问题时请附上 Python 版本、最小输入和预期结果，并删去本地凭据与用户数据。

## 许可证

本项目采用 [Apache License 2.0](LICENSE)，SPDX 标识为 `Apache-2.0`。
