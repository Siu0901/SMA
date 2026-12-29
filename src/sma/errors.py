class SmaError(Exception):
    """ 이 프로그램이 내는 예외의 공통 마더파더 """


class ConfigError(SmaError):
    """ 설정이 없거나 잘못됨 """


class SandboxError(SmaError):
    """ 읽기 전용 실행기가 제대로 막지 못한다 """


class NotifyError(SmaError):
    """알림을 보내지 못했다 """