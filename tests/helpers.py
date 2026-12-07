def settle(ui, now):
    """仅供测试：等待来源任务和历史任务完成，再由界面消费结果。"""
    for index in range(4):
        ui.refresh(now + index * 0.01)
        for task in (ui._source_task, ui._history_task):
            if task.thread:
                task.thread.join(timeout=2)
                if task.thread.is_alive():
                    raise AssertionError('background task did not finish')
