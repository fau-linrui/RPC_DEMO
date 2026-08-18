"""
demo_server.py —— 演示服务端：注册几个业务方法并启动服务。

业务代码只需要「写普通函数 + 注册」，完全不用关心网络。
运行：python demo_server.py
"""

from rpc_server import RpcServer
from rpc_protocol import RpcError

server = RpcServer(host="127.0.0.1", port=8080)


# register 本身就是一个装饰器：函数写完顺手一注册
@server.register("add")
def add(a, b):
    return a + b


@server.register("echo")
def echo(message):
    return f"回声: {message}"


@server.register("greet")
def greet(name, greeting="你好"):
    """带默认参数的方法，演示命名参数调用（params 为 dict 时走 **params）。"""
    return f"{greeting}, {name}!"


@server.register("divide")
def divide(a, b):
    if b == 0:
        # 服务端主动抛 RpcError：错误码范围 -32000 ~ -32099 留给业务自定义
        raise RpcError(-32000, "除数不能为 0")
    return a / b


if __name__ == "__main__":
    server.serve_forever()
