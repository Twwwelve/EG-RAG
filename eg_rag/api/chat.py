"""Interactive console for a persisted Agent conversation."""

import sqlite3

from ..agent.conversation import conversation_history, resume_query, run_query


def chat_console(knowledge, session_id):
    print(f"会话 ID：{session_id}")
    print("直接输入问题。/history 查看历史，/resume 恢复中断任务，/exit 退出。")
    while True:
        try:
            question = input("\n你 > ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\n已结束本次连接，可用同一会话 ID 继续。")
            return 0
        if not question:
            continue
        if question == "/exit":
            return 0
        try:
            if question == "/history":
                history = conversation_history(knowledge, session_id)
                for message in history["messages"]:
                    label = "你" if message["role"] == "user" else "Agent"
                    print(f"\n{label} > {message['content']}")
                print(f"会话状态：{history['status']}")
                continue
            if question.startswith("/") and question != "/resume":
                print("可用命令：/history、/resume、/exit。")
                continue
            if question == "/resume":
                result = resume_query(knowledge, session_id)
            else:
                result = run_query(knowledge, question, session_id=session_id)
            print(f"\nAgent > {result['answer']}")
            print(f"运行记录：{result['trace_path']}")
        except (ValueError, OSError, sqlite3.Error) as exc:
            print(f"错误：{exc}")
        except KeyboardInterrupt:
            print("\n请求已中断，可用 /resume 恢复。")
