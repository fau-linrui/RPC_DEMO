"""
rpc_protocol.py —— RPC 协议层：负责「消息的序列化」和「帧的拆分」。

RPC 要跨网络传输数据，必须解决两个问题：

问题 1：序列化 —— 内存里的 dict/参数 怎么变成可以在网上传输的字节？
  答案：JSON。本项目采用 JSON-RPC 2.0 风格的消息结构。

问题 2：帧（framing）—— TCP 是「字节流」，没有消息边界。
  如果连续发送两条消息，接收方不知道第一条在哪结束、第二条从哪开始
  （这就是著名的 TCP「粘包」问题）。
  答案：NDJSON。每条消息 = 一行 JSON，以换行符 \n 结尾。
  接收方「读一行 = 读一条完整消息」，天然解决了消息边界问题。

JSON-RPC 2.0 消息长这样：
  请求：{"jsonrpc": "2.0", "id": 1, "method": "add", "params": [1, 2]}
  成功：{"jsonrpc": "2.0", "id": 1, "result": 3}
  失败：{"jsonrpc": "2.0", "id": 1, "error": {"code": -32601, "message": "..."}}
"""

import json

# ---------- 协议常量 ----------
JSONRPC_VERSION = "2.0"

# JSON-RPC 2.0 预定义错误码（负数表示协议层/服务端错误）
PARSE_ERROR = -32700       # JSON 解析失败
INVALID_REQUEST = -32600   # 请求格式不合法
METHOD_NOT_FOUND = -32601  # 方法不存在
INVALID_PARAMS = -32602    # 参数不合法
INTERNAL_ERROR = -32603    # 服务器内部错误


class RpcError(Exception):
    """带错误码的 RPC 异常。

    普通 Exception 无法跨网络还原（对方进程里没有这个异常类），
    所以 RPC 用「错误码 + 错误消息」这种纯数据的形式传递错误，
    客户端收到后重建一个 RpcError 抛给调用者。
    """

    def __init__(self, code, message):
        self.code = code
        self.message = message
        super().__init__(f"RPC 错误 [{code}] {message}")


# ---------- 消息构造（只构造 dict，不负责编码）----------

def make_request(request_id, method, params):
    """构造请求消息。id 用于把响应和请求对应起来。"""
    return {
        "jsonrpc": JSONRPC_VERSION,
        "id": request_id,
        "method": method,
        "params": params,
    }


def make_response(request_id, result=None, error=None):
    """构造响应消息。result 和 error 二选一，和请求回带同一个 id。"""
    message = {"jsonrpc": JSONRPC_VERSION, "id": request_id}
    if error is not None:
        # 错误被编码成 {code, message} 纯数据，可以跨网络还原
        message["error"] = {"code": error.code, "message": error.message}
    else:
        message["result"] = result
    return message


# ---------- NDJSON 帧的读写（序列化 + 帧边界）----------

def write_message(writer, message):
    """发送一条消息：dict → 一行 JSON 文本 → 字节流。

    json.dumps 完成序列化；结尾追加 \n 就是「帧边界」——
    这是 NDJSON 的全部秘密。
    """
    line = json.dumps(message, ensure_ascii=False).encode("utf-8") + b"\n"
    writer.write(line)
    writer.flush()  # 立即推送到网络，否则可能留在缓冲区里


def read_message(reader):
    """接收一条消息：读一行字节 → 解析成 dict。

    返回 None 表示对端关闭了连接（EOF）。
    解析失败抛 RpcError(PARSE_ERROR)，由调用方决定怎么回复。
    """
    while True:
        raw = reader.readline()      # 关键点：一行 = 一条完整消息
        if not raw:
            return None              # 读到流末尾，连接已关闭
        line = raw.strip()
        if not line:
            continue                 # 跳过空行
        try:
            return json.loads(line)  # 反序列化：文本 → dict
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise RpcError(PARSE_ERROR, "Parse error")
