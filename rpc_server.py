"""
rpc_server.py —— RPC 服务端：注册方法、监听端口、分发调用。

服务端的职责只有两件事：

1. 维护一个「方法注册表」：{方法名 -> 真正的函数}
   客户端只能调用注册过的函数，这就是「远程方法」的由来。

2. 一个「分发循环」：对每条收到的请求消息——
      a. 解帧 + 反序列化（read_message）   → 得到请求 dict
      b. 查注册表（dispatch）             → 找到函数并执行
      c. 序列化结果（make_response + write_message）→ 发回客户端

网络细节全部被协议层屏蔽，业务代码只看到「函数被调用、返回值发回去」。
"""

import socket
import threading
import traceback

from rpc_protocol import (
    RpcError,
    make_response,
    read_message,
    write_message,
    INVALID_REQUEST,
    INVALID_PARAMS,
    METHOD_NOT_FOUND,
    INTERNAL_ERROR,
)


class RpcServer:
    def __init__(self, host="127.0.0.1", port=8080):
        self.host = host
        self.port = port
        self.methods = {}  # 方法注册表：方法名 -> 可调用对象

    # ---------- 步骤 1：注册远程方法 ----------

    def register(self, name):
        """注册装饰器：把一个函数加入注册表，供远程调用。

        用法（见 demo_server.py）：
            @server.register("add")
            def add(a, b): ...

        @server.register("add") 会先调用 register("add")，
        返回 decorator 函数，再把 add 函数传给它完成注册。
        """
        def decorator(func):
            self.methods[name] = func
            return func
        return decorator

    # ---------- 步骤 2：分发（查表 + 执行）----------

    def _dispatch(self, method, params):
        """根据方法名找到函数并执行，返回 (结果, 错误) 二元组。

        参数支持 JSON-RPC 2.0 的两种形式：
          - 位置参数：params 是 list → func(*params)
          - 命名参数：params 是 dict → func(**params)
        """
        func = self.methods.get(method)
        if func is None:
            return None, RpcError(METHOD_NOT_FOUND, f"Method not found: {method}")

        try:
            if isinstance(params, list):
                result = func(*params)        # 位置参数展开
            elif isinstance(params, dict):
                result = func(**params)       # 命名参数展开
            elif params is None:
                result = func()
            else:
                return None, RpcError(INVALID_PARAMS, "params 必须是数组或对象")
        except RpcError as error:
            return None, error                # 业务主动抛出的 RPC 错误，原样传回
        except Exception:
            traceback.print_exc()
            return None, RpcError(INTERNAL_ERROR, "服务器内部错误")
        return result, None

    # ---------- 步骤 3：连接级分发循环 ----------

    def _process_message(self, message, writer):
        """处理一条完整的请求消息。"""
        print(f"[server] 收到请求: {message}", flush=True)

        request_id = message.get("id")
        method = message.get("method")
        params = message.get("params", [])

        if not isinstance(method, str):
            write_message(writer, make_response(request_id, error=RpcError(INVALID_REQUEST, "Invalid Request")))
            return

        if request_id is None:
            # JSON-RPC 的「通知」：没有 id，只执行、不回复
            self._dispatch(method, params)
            return

        result, error = self._dispatch(method, params)
        response = make_response(request_id, result=result, error=error)
        write_message(writer, response)
        print(f"[server] 返回响应: {response}", flush=True)

    def _handle_client(self, conn, addr):
        """服务一个客户端连接的完整生命周期：读一行 → 处理 → 写一行，循环。"""
        print(f"[server] 客户端已连接: {addr}", flush=True)
        reader = conn.makefile("rb")  # 把 socket 包装成文件对象，方便按行读写
        writer = conn.makefile("wb")
        try:
            while True:
                try:
                    message = read_message(reader)
                except RpcError as error:
                    # JSON 解析失败：按规范回 PARSE_ERROR（id 未知，用 null）
                    write_message(writer, make_response(None, error=error))
                    continue
                if message is None:
                    break  # 客户端断开
                self._process_message(message, writer)
        except (OSError, BrokenPipeError):
            pass  # 客户端异常断开，忽略
        finally:
            try:
                conn.close()
            except OSError:
                pass
        print(f"[server] 客户端断开: {addr}", flush=True)

    # ---------- 步骤 4：监听端口 ----------

    def serve_forever(self):
        """创建 TCP 监听，每来一个连接就开一个线程服务它。"""
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server_socket:
            server_socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            server_socket.bind((self.host, self.port))
            server_socket.listen(5)
            print(f"[server] RPC 服务已启动，监听 {self.host}:{self.port}，Ctrl+C 退出", flush=True)

            while True:
                conn, addr = server_socket.accept()
                # 每连接一个线程：多个客户端可以同时被服务
                # daemon=True：主线程退出时这些线程自动结束
                threading.Thread(target=self._handle_client, args=(conn, addr), daemon=True).start()
