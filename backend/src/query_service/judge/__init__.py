"""LLM Judge: SQL을 만들기 전에 Query IR이 질문의 뜻과 같은지 검사한다 (이슈 #26).

- models.py: Judge 입력(JudgeRequest)과 Claude가 돌려주는 판정 형식(JudgeVerdict)
- prompt.py: 오류 종류 정의와 공유용 합성 카탈로그로 만든 system 프롬프트
- claude.py: Claude 호출. 응답이 형식과 다르거나 잘리면 판정 실패(None)로 돌려준다
- decision.py: 판정을 그래프가 쓸 결과(JudgeDecision)로 바꾼다

Judge는 질문과 IR만 본다. 실행 결과(행, 금액)는 받지 않으므로 데이터가 Claude로 나가지 않는다.
그래프 연결: ports.QueryJudge(교체 자리), graph/nodes.py의 judge 노드,
wiring.py의 QUERY_SERVICE_JUDGE=off|claude (켜기·끄기, B1/B2 비교).
"""

from query_service.judge.claude import Judge, claude_judge
from query_service.judge.decision import JudgeDecision, JudgeService, decide
from query_service.judge.models import ErrorType, JudgeRequest, JudgeVerdict

__all__ = [
    "ErrorType",
    "Judge",
    "JudgeDecision",
    "JudgeRequest",
    "JudgeService",
    "JudgeVerdict",
    "claude_judge",
    "decide",
]
