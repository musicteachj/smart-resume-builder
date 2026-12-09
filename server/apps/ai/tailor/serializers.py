"""Request and response shapes for the tailoring endpoints (`views.py`). The SSE events reuse the response
serializers, so a question or a result looks the same in the stream and in `GET tailor-runs/<id>`."""

from drf_spectacular.utils import PolymorphicProxySerializer
from rest_framework import serializers

from apps.accounts.serializers import AIUsageSerializer
from apps.resumes.serializers import OwnedResumeField

from ..models import TailorRun
from . import calls, runs

POSTING_MAX = TailorRun._meta.get_field("job_description").max_length  # 8000


# --- requests ------------------------------------------------------------------------------------------

class TailorRunStartSerializer(serializers.Serializer):
    resume_id = OwnedResumeField(help_text="The résumé to tailor: its bank fills an empty bank, and its personal "
                                           "info, education, and projects are copied into the result.")
    job_description = serializers.CharField(max_length=POSTING_MAX, help_text="The job posting, 1 to 8000 characters.")


class TailorAnswerSerializer(serializers.Serializer):
    question_id = serializers.CharField(max_length=64)
    has_experience = serializers.BooleanField()
    text = serializers.CharField(max_length=runs.ANSWER_MAX, required=False, allow_blank=True, default="",
                                 help_text="The answer, 1 to 500 characters when has_experience is true; ignored "
                                           "otherwise.")


class TailorAnswersSerializer(serializers.Serializer):
    answers = TailorAnswerSerializer(many=True, max_length=2 * calls.MAX_QUESTIONS,
                                     help_text="One answer per question shown, a declined one included.")

    def validate_answers(self, value):
        ids = [a["question_id"] for a in value]
        if len(ids) != len(set(ids)):
            raise serializers.ValidationError("Each question can be answered once.")
        return value


# --- responses -----------------------------------------------------------------------------------------

class TailorStepSerializer(serializers.Serializer):
    step = serializers.CharField()
    summary = serializers.CharField()
    at = serializers.CharField(help_text="When the step finished (ISO 8601).")


class TailorQuestionSerializer(serializers.Serializer):
    id = serializers.CharField()
    kind = serializers.ChoiceField(choices=["gap", "number", "conflict"])
    topic = serializers.CharField()
    entry_id = serializers.CharField(allow_null=True)
    text = serializers.CharField()
    suggested_answer = serializers.CharField(
        allow_null=True,
        help_text="The demo's hand-written sample answer (guests only); null otherwise.",
    )


class TailorCitedSerializer(serializers.Serializer):
    text = serializers.CharField()
    entry_ids = serializers.ListField(child=serializers.CharField())


class TailorDraftRoleSerializer(serializers.Serializer):
    entry_id = serializers.CharField()
    bullets = TailorCitedSerializer(many=True)


class TailorDraftSerializer(serializers.Serializer):
    summary = serializers.CharField(allow_blank=True)
    roles = TailorDraftRoleSerializer(many=True)
    skills = TailorCitedSerializer(many=True)


class TailorFindingSerializer(serializers.Serializer):
    claim = serializers.CharField(allow_blank=True)
    problem = serializers.ChoiceField(choices=["untraceable", "conflict"])
    entry_id = serializers.CharField(allow_null=True)
    question = serializers.CharField(allow_null=True)
    question_id = serializers.CharField(allow_null=True)
    topic = serializers.CharField(allow_null=True)
    declined = serializers.BooleanField(required=False, default=False)


class TailorFixedSerializer(serializers.Serializer):
    claim = serializers.CharField(help_text="The claim as the fact-check flagged it, before the answer.")
    question = serializers.CharField(allow_blank=True, help_text="The question the person answered.")
    question_id = serializers.CharField()
    topic = serializers.CharField(allow_blank=True)


class TailorResultSerializer(serializers.Serializer):
    draft = TailorDraftSerializer()
    removed = serializers.ListField(child=serializers.CharField(), help_text="Claims removed: no entry supports them.")
    match_score = serializers.IntegerField(allow_null=True)
    findings = TailorFindingSerializer(many=True)
    fixed = TailorFixedSerializer(
        many=True, required=False, default=list,
        help_text="Conflicts the person settled by answering a question (not declined), every pause of the run. A "
                  "claim that is also in `removed` was taken out after all.",
    )
    score_before_removal = serializers.BooleanField(
        required=False, default=False, help_text="True when the score was given to a draft that still had the "
                                                 "removed claims.",
    )


class TailorRunSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    status = serializers.ChoiceField(choices=TailorRun.Status.choices)
    job_title = serializers.CharField(allow_blank=True)
    job_description = serializers.CharField()
    created_at = serializers.DateTimeField()
    source_resume_id = serializers.UUIDField(allow_null=True)
    steps = TailorStepSerializer(many=True)
    pending_questions = TailorQuestionSerializer(many=True)
    result = TailorResultSerializer(allow_null=True)
    result_resume_id = serializers.UUIDField(allow_null=True)
    live = serializers.BooleanField(
        help_text="True while a stream holds the run (an unexpired lease): a step is still running on the server, so "
                  "continue and delete would answer 409 `run_busy`. Poll until it is false."
    )


class TailorErrorSerializer(serializers.Serializer):
    code = serializers.CharField()
    detail = serializers.CharField()


class TailorUsageLimitSerializer(serializers.Serializer):
    """`_gate`'s 429 for an account over its daily or monthly count (the shape every AI endpoint uses)."""

    detail = serializers.CharField()
    scope = serializers.CharField(help_text='"daily" or "monthly".')
    ai_usage = AIUsageSerializer()


TailorLimitError = PolymorphicProxySerializer(
    component_name="TailorLimitError",
    serializers=[TailorErrorSerializer, TailorUsageLimitSerializer],
    resource_type_field_name=None,
)


# --- the stream's events ----------------------------------------------------------------------------------
# Each Server-Sent Event is `event: <name>` plus one `data:` line of JSON. These describe one event as
# `{event, data}`: a client that parses the stream builds that pair and narrows on `event`.

class TailorRunEventDataSerializer(serializers.Serializer):
    run_id = serializers.UUIDField()


class TailorStepEventDataSerializer(serializers.Serializer):
    step = serializers.CharField()
    summary = serializers.CharField()


class TailorQuestionsEventDataSerializer(serializers.Serializer):
    questions = TailorQuestionSerializer(many=True)


class TailorResultEventDataSerializer(serializers.Serializer):
    result = TailorResultSerializer(allow_null=True)
    result_resume_id = serializers.UUIDField(allow_null=True)


class TailorRunEventSerializer(serializers.Serializer):
    event = serializers.ChoiceField(choices=["run"])
    data = TailorRunEventDataSerializer()


class TailorStepEventSerializer(serializers.Serializer):
    event = serializers.ChoiceField(choices=["step"])
    data = TailorStepEventDataSerializer()


class TailorQuestionsEventSerializer(serializers.Serializer):
    event = serializers.ChoiceField(choices=["questions"])
    data = TailorQuestionsEventDataSerializer()


class TailorResultEventSerializer(serializers.Serializer):
    event = serializers.ChoiceField(choices=["result"])
    data = TailorResultEventDataSerializer()


class TailorErrorEventSerializer(serializers.Serializer):
    event = serializers.ChoiceField(choices=["error"])
    data = TailorErrorSerializer()


TailorStreamEvent = PolymorphicProxySerializer(
    component_name="TailorStreamEvent",
    serializers={
        "run": TailorRunEventSerializer,
        "step": TailorStepEventSerializer,
        "questions": TailorQuestionsEventSerializer,
        "result": TailorResultEventSerializer,
        "error": TailorErrorEventSerializer,
    },
    resource_type_field_name="event",
)
