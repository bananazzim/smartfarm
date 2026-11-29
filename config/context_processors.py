from django.conf import settings


def gso_flags(request):
    """화면 공통 플래그. 4.13에서 정리한 이전 기능(센서 3개 최적 배치 추천)을 메뉴에 보일지 정한다."""
    return {"gso_legacy_optimization": getattr(settings, "GSO_LEGACY_OPTIMIZATION", False)}
