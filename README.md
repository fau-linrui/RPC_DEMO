# 最简 RPC Demo（Python）

一个**零第三方依赖**（只用标准库 `socket` / `json` / `threading`）、总共约 300 行的 RPC 示例项目。
它把 RPC 的核心机制全部手工实现一遍，让你看清"远程调用"的每个环节到底发生了什么。

技术栈：**TCP socket + JSON-RPC 2.0 风格消息 + NDJSON 帧格式**。

---

## 1. RPC 是什么（30 秒回顾）

RPC（Remote Procedure Call，远程过程调用）：**像调用本地函数一样，调用运行在另一个进程/机器上的函数**。

```
本地调用:  result = add(1, 2)          # 函数就在当前进程里
远程调用:  result = stub.add(1, 2)     # 函数在另一个进程里，但写法几乎一样
```

要做到这一点，必须解决三个问题：

| 问题 | 本项目的答案 |
|------|--------------|
| 参数/返回值怎么变成字节？（序列化） | JSON（JSON-RPC 2.0 消息结构） |
| 怎么知道一条消息在哪结束？（帧边界） | NDJSON：一条消息一行，`\n` 结尾 |
| 响应和请求怎么对应？（匹配） | 请求带自增 `id`，响应回带同一个 `id` |

---

## 2. 项目结构

```
RPC_DEMO/
├── rpc_protocol.py   # 协议层：消息构造 + 序列化 + NDJSON 帧读写（约 100 行）
├── rpc_server.py     # 服务端：方法注册表 + 分发循环 + TCP 监听（约 130 行）
├── rpc_client.py     # 客户端：桩(Stub) + id 匹配 + 后台接收线程（约 110 行）
├── demo_server.py    # 业务：注册 add/echo/greet/divide 并启动
├── demo_client.py    # 业务：调用远程方法，演示正常/异常/方法不存在
└── README.md         # 本文档
```

分层设计：**业务代码（demo） → RPC 框架（server/client） → 协议（protocol） → 网络（socket）**。
每一层只依赖下一层，这是所有 RPC 框架的通用结构。

---

## 3. 运行方法

开两个终端：

```bash
# 终端 1：启动服务端
python demo_server.py

# 终端 2：运行客户端
python demo_client.py
```

服务端输出（能看到线上跑的真实消息）：

```
[server] RPC 服务已启动，监听 127.0.0.1:8080，Ctrl+C 退出
[server] 客户端已连接: ('127.0.0.1', 54321)
[server] 收到请求: {'jsonrpc': '2.0', 'id': 1, 'method': 'add', 'params': [1, 2]}
[server] 返回响应: {'jsonrpc': '2.0', 'id': 1, 'result': 3}
...
```

客户端输出：

```
stub.add(1, 2)                  -> 3
stub.echo('你好，RPC')           -> 回声: 你好，RPC
stub.greet(name='小明',          -> 早上好, 小明!
        greeting='早上好')
stub.divide(10, 0)             -> 捕获到: RPC 错误 [-32000] 除数不能为 0
stub.no_such_method(1)          -> 捕获到: RPC 错误 [-32601] Method not found: no_such_method
```

---

## 4. 一次调用的完整旅程

以 `stub.add(1, 2)` 为例，两端各发生了这些事：

```
客户端进程                                    服务端进程
──────────────────────────────────────────── ────────────────────────────────
1. stub.add(1,2)
   → __getattr__ 拦截，变成
     client.call("add", 1, 2)

2. 生成请求 id=1，注册等待者
   {1: event}

3. 序列化 + 帧化：
   {"jsonrpc":"2.0","id":1,
    "method":"add","params":[1,2]}\n
        │  TCP 字节流  ─────────────────────► 4. 解帧：读一行
        │                                       反序列化：得到 dict

7. 后台线程读到响应                    ◄───    5. 查注册表找到 add 函数
   id=1 → 唤醒等待者                            执行 add(1,2) = 3

8. call() 取出 result=3 返回            ────►   6. 构造响应 + 序列化 + 帧化：
   stub.add(1,2) 得到 3，                     {"jsonrpc":"2.0","id":1,
   调用者毫无网络感知                                "result":3}\n
```

---

## 5. 代码走读

### 5.1 `rpc_protocol.py` —— 协议层（最重要的两个概念）

**概念 A：序列化。** 网络只能传字节，dict 必须变成 JSON 文本：

```python
def write_message(writer, message):
    line = json.dumps(message, ensure_ascii=False).encode("utf-8") + b"\n"
    writer.write(line)
    writer.flush()
```

**概念 B：帧边界（NDJSON）。** 注意结尾的 `b"\n"` —— 这是本项目的灵魂。
TCP 是字节流，没有消息边界：连发两条消息，对方收到的是一坨连续的字节，
不知道第一条在哪结束（"粘包"问题）。而 `\n` 让接收方可以**按行读**：

```python
def read_message(reader):
    raw = reader.readline()   # 读一行 = 拿到一条完整消息，天然解决粘包
    if not raw:
        return None           # EOF：对端关闭连接
    return json.loads(raw.strip())  # 反序列化：JSON 文本 → dict
```

每条消息一行、行尾换行，这就是 **NDJSON（Newline Delimited JSON）**。
它是流式 RPC（如 LSP 语言服务器协议、很多 AI 工具的 stdio 通信）的标准做法。

**概念 C：错误怎么跨网络？** 普通异常对象无法传输（对方进程没有这个类），
所以 RPC 把错误编码成纯数据 `{"code": -32601, "message": "..."}`，客户端收到后重建异常：

```python
class RpcError(Exception):
    def __init__(self, code, message):
        self.code = code        # 错误码：协议预定义负数，业务自定义 -32000~-32099
        self.message = message  # 人类可读的错误描述
```

消息构造只返回 dict，编码交给 `write_message`，职责单一：

```python
def make_request(request_id, method, params):
    return {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}

def make_response(request_id, result=None, error=None):
    message = {"jsonrpc": "2.0", "id": request_id}   # 回带同一个 id！
    if error is not None:
        message["error"] = {"code": error.code, "message": error.message}
    else:
        message["result"] = result
    return message
```

### 5.2 `rpc_server.py` —— 服务端：注册表 + 分发

服务端做的事概括成一句话：**查表，调函数，把结果发回去**。

**注册表** —— "远程方法"就是"注册过的本地函数"：

```python
self.methods = {}  # {方法名: 函数}

def register(self, name):
    def decorator(func):        # @server.register("add") 先调 register("add")，
        self.methods[name] = func  # 返回的 decorator 再接收被装饰的函数完成注册
        return func
    return decorator
```

**分发** —— 根据参数形式选择 `*params` 还是 `**params`：

```python
def _dispatch(self, method, params):
    func = self.methods.get(method)
    if func is None:
        return None, RpcError(METHOD_NOT_FOUND, f"Method not found: {method}")
    try:
        if isinstance(params, list):
            result = func(*params)     # 位置参数: [1, 2] → add(1, 2)
        elif isinstance(params, dict):
            result = func(**params)    # 命名参数: {"a":1,"b":2} → add(a=1, b=2)
        ...
    except RpcError as error:
        return None, error             # 业务错误原样传回
    except Exception:
        return None, RpcError(INTERNAL_ERROR, "服务器内部错误")  # 兜底
    return result, None
```

注意返回值设计成 `(result, error)` 二元组而不是抛异常 —— 服务端把异常**转换成数据**，
响应消息里带上 `error` 字段，客户端再**从数据还原异常**。这是 RPC 错误处理的经典模式。

**连接循环** —— 一个连接 = "读一行 → 处理 → 写一行" 的无限循环：

```python
while True:
    message = read_message(reader)      # 阻塞读一行
    if message is None:
        break                           # 客户端断开
    self._process_message(message, writer)
```

**监听** —— 每连接一个线程，多个客户端可同时被服务：

```python
while True:
    conn, addr = server_socket.accept()
    threading.Thread(target=self._handle_client, args=(conn, addr), daemon=True).start()
```

顺带支持了 JSON-RPC 的「通知」：`id` 为 `None` 的请求只执行不回复
（见 `_process_message`，适合"打日志、发心跳"这类不需要结果的场景）。

### 5.3 `rpc_client.py` —— 客户端：桩 + id 匹配

**桩（Stub）** —— 让远程调用长得像本地调用，只靠一个 `__getattr__`：

```python
class RpcStub:
    def __getattr__(self, name):          # 访问不存在的属性时被调用
        def remote_call(*args, **kwargs):
            return self._client.call(name, *args, **kwargs)  # 变成远程调用
        return remote_call

stub.add(1, 2)   # Python 找不到 add 属性 → __getattr__("add") → call("add", 1, 2)
```

**id 匹配** —— 同步语义 + 异步网络之间的桥梁：

```python
def call(self, method, *args, **kwargs):
    request_id = next(self._ids)              # 自增 id: 1, 2, 3...
    event = threading.Event()
    slot = {}
    def on_response(message):
        slot["message"] = message
        event.set()                           # 响应到达，唤醒等待
    self._pending[request_id] = on_response   # 登记：这个 id 归我

    write_message(self._writer, make_request(request_id, method, params))  # 发请求
    event.wait(timeout=10)                    # 阻塞等响应

    message = slot["message"]
    if "error" in message:                    # 把错误数据还原成异常抛给调用者
        raise RpcError(message["error"]["code"], message["error"]["message"])
    return message["result"]
```

**为什么需要后台接收线程？** `call()` 是同步阻塞的，但网络数据是异步到达的。
所以客户端启动一个专职线程跑 `_receive_loop()`：不停地读响应，按 id 查 `_pending`
表找到等待者并唤醒。有了 id 匹配，**多个并发调用、响应乱序返回都不会串线**
—— 这正是 HTTP/1.1 做不到、而 RPC 默认支持的能力。

### 5.4 `demo_server.py` / `demo_client.py` —— 业务层

框架搭好后，业务代码几乎和写普通函数没有区别。服务端：

```python
@server.register("add")
def add(a, b):
    return a + b
```

客户端：

```python
stub = RpcStub(RpcClient("127.0.0.1", 8080))
stub.add(1, 2)          # 远程调用，结果 3
stub.divide(10, 0)      # 服务端抛 RpcError(-32000) → 本地捕获到异常
stub.no_such_method(1)  # → RpcError(-32601) Method not found
```

---

## 6. 核心知识点对照表

| RPC 概念 | 在哪一行代码体现 |
|----------|------------------|
| 序列化 / 反序列化 | `write_message` / `read_message`（json.dumps / json.loads） |
| 帧边界（解决粘包） | 每条消息末尾的 `\n`，按行读（NDJSON） |
| 方法名 + 参数 | 请求消息的 `method` / `params` 字段 |
| 请求-响应匹配 | 请求 `id`，响应回带 `id`，客户端 `_pending` 表 |
| 桩 / 代理（Stub） | `RpcStub.__getattr__` |
| 方法注册与分发 | `RpcServer.register` / `_dispatch` |
| 错误跨网络传递 | `RpcError` 的 code+message → 客户端重建异常 |
| 通知（无需响应） | 请求 `id` 为 null，服务端只执行不回复 |

---

## 7. 动手练习（加深理解）

1. **看看线上字节流**：在服务端 `_process_message` 里打印出原始的"一行 JSON"文本，感受 NDJSON 帧格式。
2. **实现 batch 批量调用**：JSON-RPC 2.0 支持一次发送一个数组包含多个请求，试试让 `call_batch` 支持它。
3. **断网实验**：运行客户端后把服务端 Ctrl+C 杀掉，再调用一次方法，观察超时异常（`-32000`）如何被抛出。
4. **加一个"通知"方法**：比如客户端定时上报心跳 `notify("ping")`（无 id），服务端只打印不回复。
5. **换传输层**：把 TCP 换成 stdin/stdout（子进程管道），你会发现协议层一行都不用改 —— 这就是分层的好处。
6. **对比真实框架**：读 gRPC / JSON-RPC 官方文档，你会发现它们只是把本项目里的每一层做得更工程化：二进制序列化（protobuf）、连接池、负载均衡、服务发现……
