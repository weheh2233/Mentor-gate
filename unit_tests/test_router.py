"""路由纯函数单测：不连数据库、不调模型。"""

import pytest

from app.agents.router import route_message


@pytest.mark.parametrize(
    "text, expected",
    [
        # 计划类
        ("帮我上手这个项目", "plan"),
        ("想系统学一下这个项目，从哪开始", "plan"),
        ("给我一条学习路径", "plan"),
        ("give me a roadmap for this repo", "plan"),
        # 代码类
        ("chat_stream 在哪定义？", "code"),
        ("看一下 app/api.py 的实现", "code"),
        ("@get_agent 是做什么的", "code"),
        ("项目目录结构是怎样的", "code"),
        ("where is chat_stream defined?", "code"),
        # 文档类
        ("培训手册里请假流程怎么规定？", "doc"),
        ("课件里讲的规范是什么", "doc"),
        ("说明书里有没有提到", "doc"),
        # 混合类
        ("文档里说的接口在代码里是怎么实现的？", "both"),
        ("手册里的流程，对应代码在哪实现", "both"),
        # 闲聊类
        ("你好", "chat"),
        ("今天几号", "chat"),
    ],
)
def test_route_covers_five_classes(text, expected):
    decision = route_message(text)
    assert decision.route == expected, decision.reason
    assert decision.reason


@pytest.mark.parametrize("text", ["", "   ", "？？？", "\n\t"])
def test_empty_or_punctuation_is_chat(text):
    decision = route_message(text)
    assert decision.route == "chat"
    assert decision.needs_model is False


@pytest.mark.parametrize("text", ["这个怎么弄", "那个怎么办", "帮我看看这个"])
def test_vague_message_flags_model_review(text):
    decision = route_message(text)
    assert decision.route == "chat"
    assert decision.needs_model is True


def test_strong_signal_beats_vague_word():
    decision = route_message("这个函数在哪定义")
    assert decision.route == "code"
    assert decision.needs_model is False


def test_plan_beats_code_when_both_present():
    decision = route_message("帮我上手这个代码项目，从哪开始")
    assert decision.route == "plan"