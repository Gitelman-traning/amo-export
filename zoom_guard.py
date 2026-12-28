"""Shared safeguards and reporting for the two Zoom queues."""
from collections import Counter

# Failures tied to one recording do not establish a service outage.
INDIVIDUAL = {'INVALID_SHARE_URL', 'RECORDING_NOT_FOUND', 'PASSCODE_REQUIRED',
              'STILL_ON_NEED_PASSWORD_PAGE', 'WRONG_PASSCODE', 'EMPTY_TRANSCRIPT',
              'NO_ZOOM_LINK', 'RECORDING_PAGE_NOT_READY', 'RECORDING_CHANGED', 'RECORDING_CONFLICT'}


class StopGuard:
    """Stop issuing jobs after three consecutive matching infrastructure errors."""
    def __init__(self):
        self.errors = Counter()
        self.stopped = ''
        self.last = ''
        self.count = 0

    def observe(self, reason=''):
        if reason:
            self.errors[reason] += 1
        self.count = self.count + 1 if reason and reason == self.last else 1
        self.last = reason
        if not self.stopped and reason and reason not in INDIVIDUAL:
            if reason == 'DEEPGRAM_NO_BALANCE' or self.count >= 3:
                self.stopped = reason


def description(code):
    return {
        'DOWNLOAD_MENU_NOT_FOUND': 'Zoom не показал меню скачивания',
        'AUDIO_PICKER_FAILED': 'не удалось выбрать аудио в Zoom',
        'RECORDING_CHANGED': 'перед сохранением изменилась привязка записи',
        'RECORDING_CONFLICT': 'нужно проверить принадлежность записи',
        'NO_AUDIO_URL': 'Zoom не вернул ссылку на аудио',
        'NO_FILES_CAPTURED': 'Zoom не отдал файлы',
        'DEEPGRAM_NO_BALANCE': 'нет средств на Deepgram (402)',
        'STILL_ON_NEED_PASSWORD_PAGE': 'Zoom не принял код',
        'PASSCODE_REQUIRED': 'нет кода доступа',
        'RECORDING_NOT_FOUND': 'запись не найдена в Zoom',
        'UNKNOWN_INITIAL_PAGE_STATE': 'не удалось открыть страницу Zoom',
        'EMPTY_TRANSCRIPT': 'распознавание вернуло пустой текст',
    }.get(code, code)


def report(done, queue, skipped, guard, reused=0):
    failed = sum(guard.errors.values())
    if guard.stopped or (failed and not done):
        title = '🔴 Zoom · обработка остановлена' if guard.stopped else '🔴 Zoom · нет новых расшифровок'
    elif failed or skipped:
        title = '🟡 Zoom · обработана часть очереди'
    else:
        title = '🟢 Zoom · расшифровки готовы'
    parts = [title, f'Записано: {done} (из Штаба: {reused}). Ошибок: {failed}.',
             f'Осталось: {queue-done}, из них не запускали: {skipped}.']
    if guard.stopped:
        parts.append('Автостоп — ' + description(guard.stopped))
    parts.extend(f'{description(code)} — {n}' for code, n in guard.errors.most_common(5))
    return '\n'.join(parts)
