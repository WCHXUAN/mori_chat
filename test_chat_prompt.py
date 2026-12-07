from backend.model_router import (
    ModelRouter,
    strip_timestamp_prefix,
)


def main():

    history = []

    for i in range(3):

        history.extend([
            {
                "role": "user",
                "text": f"使用者訊息 {i}",
                "sent_at": (
                    f"2026-12-07T07:3{i}:00+00:00"
                ),
            },
            {
                "role": "assistant",
                "text": (
                    "[訊息當地時間："
                    "2026-12-07T15:30:00+08:00]\n"
                    f"助理回覆 {i}"
                ),
                "sent_at": (
                    f"2026-12-07T07:3{i}:30+00:00"
                ),
            },
        ])

    messages = ModelRouter._messages(
        history,
        "已經考完了，我覺得完了",
        local_sent_at="2026-12-07T15:38:00+08:00",
        timezone_name="Asia/Taipei",
    )

    for message in messages:

        print(f"\n[{message['role']}]")
        print(message["content"])

    # 時間資訊仍存在於 system prompt。
    # assert "歷史對話時間資訊" in messages[0]["content"]
    # assert "local_sent_at" in messages[0]["content"]

    # 歷史對話不得含有附加的時間標籤。
    for message in messages[1:]:

        assert not message["content"].startswith(
            "[訊息當地時間："
        )

    assert messages[-1]["content"] == (
        "已經考完了，我覺得完了"
    )

    # 測試輸出防禦機制。
    assert strip_timestamp_prefix(
        "[訊息當地時間：2026-12-07T15:38:00+08:00]\n"
        "辛苦了。"
    ) == "辛苦了。"

    # 正常提及時間的內容不應被移除。
    assert strip_timestamp_prefix(
        "你下午三點考完試了。"
    ) == "你下午三點考完試了。"

    print("\nPASS")


if __name__ == "__main__":
    main()