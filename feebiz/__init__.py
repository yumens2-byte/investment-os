"""feebiz — SNS 고객 유입 콘텐츠 파이프라인 (DN2027_0156).

facts → (Claude 예약 작업: 원고) → weekly → publish(수동 live) → guard · metrics
표준 라이브러리 외 의존성은 facts·render·video·tts·zernio_v2·notify·ledger 에서만 지연 사용한다.
"""

VERSION = "1.0.0"
