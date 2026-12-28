"""面向用户的可读错误类型，与 SDK / 网络异常区分开。

继承 ValueError 是刻意的：`agent.main()` 的启动段用 `except (OSError, ValueError)`
捕获配置问题，工具层历史上也抛 ValueError，保持继承关系可以让新类型平滑接入
而不改动既有的捕获范围。

@changelog
| 版本 | 变更说明 | 关联 |
| v5.0.0 | 区分用户可读错误与传输层异常 | REQ: v5 错误分类 TECH: AgentError 继承 ValueError |
/@changelog

@author charleswwu
"""


class AgentError(ValueError):
    """信息本身对用户有意义、可以原文展示的错误。

    与之相对的是 SDK、网络和编程错误：那些只应显示通用提示，细节留给
    SDD_DEBUG=1 时的 traceback。
    """
