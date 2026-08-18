"""
demo_client.py —— 演示客户端：用 stub 像调本地函数一样调远程方法。

运行前请先启动 demo_server.py，然后：python demo_client.py
"""

from rpc_client import RpcClient, RpcStub
from rpc_protocol import RpcError

# 1. 建立连接
client = RpcClient("127.0.0.1", 8080)

# 2. 包一层桩：此后 stub.xxx(...) 全部变成远程调用
stub = RpcStub(client)

# 3. 像调本地函数一样调用远程方法
print("stub.add(1, 2)                  ->", stub.add(1, 2))
print("stub.echo('你好，RPC')           ->", stub.echo("你好，RPC"))
print("stub.greet(name='小明',          ->", stub.greet(name="小明", greeting="早上好"))
print("        greeting='早上好')")

# 4. 错误处理：服务端抛出的业务错误会原样变成本地异常
try:
    stub.divide(10, 0)
except RpcError as error:
    print(f"stub.divide(10, 0)             -> 捕获到: {error}")

# 5. 调用不存在的方法：返回 JSON-RPC 标准错误码 -32601
try:
    stub.no_such_method(1)
except RpcError as error:
    print(f"stub.no_such_method(1)          -> 捕获到: {error}")

client.close()
