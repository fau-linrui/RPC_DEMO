"""
rpc_client.py —— RPC 客户端：把「本地函数调用」翻译成「网络消息」。

客户端要解决两个核心问题：

问题 1：怎么让远程调用「看起来像」本地调用？
  答案：Stub（桩 / 代理）。RpcStub 用 __getattr__ 拦截属性访问：
      stub.add(1, 2)  →  client.call("add", [1, 2])
  调用者完全感觉不到网络的存在，这就是 RPC 的初衷。

问题 2：响应回来时，怎么知道它对应哪个请求？
  答案：请求 id。每个请求带一个自增 id，响应回带同一个 id。
  客户端维护一张 {id -> 等待者} 的表，后台线程收到响应后按 id 唤醒
  对应的调用者。这样即使响应乱序返回、多个调用并发进行也不会串。

为什么需要后台接收线程？
  因为「同步调用」的语义是：发起请求 → 阻塞等待 → 返回结果。
  而网络数据是异步到达的，必须有一个线程负责读网络、按 id 投递。
"""

import itertools
import socket
import threading

from rpc_protocol import RpcError, make_request, read_message, write_message


class RpcClient:
    """底层客户端：负责连接、发请求、收响应、按 id 匹配。"""

    def __init__(self, host="127.0.0.1", port=8080):
        # TCP 连接 + 按行读写的文件包装
        self._socket = socket.create_connection((host, port))
        self._reader = self._socket.makefile("rb")
        self._writer = self._socket.makefile("wb")

        self._ids = itertools.count(1)   # 请求 id 自增器：1, 2, 3, ...
        self._pending = {}               # {id: 回调}，等待响应中
        self._lock = threading.Lock()    # 保护 _pending 和写操作

        # 后台线程：专职读网络上的响应，按 id 唤醒等待者
        self._receiver = threading.Thread(target=self._receive_loop, daemon=True)
        self._receiver.start()

    def _receive_loop(self):
        """持续读响应消息，投递给对应的调用者。"""
        while True:
            message = read_message(self._reader)
            if message is None:
                break  # 连接被关闭
            request_id = message.get("id")
            with self._lock:
                callback = self._pending.pop(request_id, None)
            if callback is not None:
                callback(message)  # 唤醒正在等待这个 id 的 call()

    def call(self, method, *args, **kwargs):
        """发起一次远程调用，阻塞直到收到响应。

        stub.add(1, 2) 最终走到这里：
          1. 生成唯一 id
          2. 注册一个等待者（Event + 槽位）
          3. 发送请求消息
          4. 阻塞等待，直到后台线程把响应投递进来
          5. 取出 result 返回，或把 error 重建成异常抛出
        """
        # 参数打包：有命名参数用 dict，否则用位置参数 list
        params = kwargs if kwargs else list(args)

        with self._lock:
            request_id = next(self._ids)
            event = threading.Event()
            slot = {}  # 存放响应的槽位

            def on_response(message):
                slot["message"] = message  # 把响应放进去
                event.set()                # 然后唤醒等待者

            self._pending[request_id] = on_response
            # 发送请求（在锁内，保证消息和 pending 注册顺序一致）
            write_message(self._writer, make_request(request_id, method, params))

        # 阻塞等待响应（10 秒超时，防止对端故障时永久卡死）
        if not event.wait(timeout=10):
            with self._lock:
                self._pending.pop(request_id, None)
            raise RpcError(-32000, f"请求超时: {method}")

        message = slot["message"]
        if "error" in message:
            # 服务端的错误是 {code, message} 纯数据，重建为本地异常抛给调用者
            err = message["error"]
            raise RpcError(err["code"], err["message"])
        return message["result"]

    def close(self):
        try:
            self._socket.close()
        except OSError:
            pass


class RpcStub:
    """桩（Stub）：把任意属性访问变成远程方法调用。

    这是 RPC「像调本地函数一样调远程函数」的关键一步：
        stub.add(1, 2)
    → Python 在 stub 上找不到 add 属性 → 触发 __getattr__("add")
    → 返回一个闭包 remote_call → 调用时执行 client.call("add", 1, 2)
    """

    def __init__(self, client):
        self._client = client

    def __getattr__(self, name):
        # 注意：以 _ 开头的属性是内部成员，不走远程调用
        if name.startswith("_"):
            raise AttributeError(name)

        def remote_call(*args, **kwargs):
            return self._client.call(name, *args, **kwargs)

        return remote_call
