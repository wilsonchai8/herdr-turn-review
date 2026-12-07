"""单个后台任务槽；线程只计算结果，界面线程负责应用状态。"""
from queue import Empty, SimpleQueue
from threading import Thread


class BackgroundTask:
    def __init__(self):
        self.thread = None
        self.results = SimpleQueue()
        self.closed = False

    def start(self, key, operation):
        if self.closed or self.thread is not None and self.thread.is_alive():
            return False

        def run():
            try:
                result = {'key': key, 'value': operation(), 'error': None}
            except Exception as error:
                result = {'key': key, 'value': None, 'error': str(error)}
                diagnostics = getattr(error, 'turn_review_diagnostics', None)
                if isinstance(diagnostics, dict):
                    result['diagnostics'] = diagnostics
            if not self.closed:
                self.results.put(result)

        self.thread = Thread(target=run, name='turn-review-source', daemon=True)
        self.thread.start()
        return True

    def take(self):
        try:
            return self.results.get_nowait()
        except Empty:
            return None

    def close(self):
        self.closed = True
