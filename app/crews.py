"""CrewAI agents: they write the confirmation email (step 7) and review the customer's reply (step 9)."""
import json
from crewai import Agent, Crew, Process, Task
from .llm import crew_llm
from .schemas import EmailParts, QuestionSet, VerdictSet


def _pyd(out, idx, model):
    """Get a pydantic result from a crew output, with a JSON fallback."""
    try:
        task_out = out.tasks_output[idx]
        if getattr(task_out, "pydantic", None) is not None:
            return task_out.pydantic
        raw = task_out.raw
    except Exception:
        raw = getattr(out, "raw", "")
    raw = (raw or "").strip()
    if raw.startswith("```"):
        raw = raw.strip("`").split("\n", 1)[-1]
    return model.model_validate(json.loads(raw[raw.index("{"): raw.rindex("}") + 1]))


def build_email_crew() -> Crew:
    llm = crew_llm()
    analyst = Agent(
        role="Requirements Gap Analyst",
        goal="Turn each missing or unclear project detail into one short, polite, specific question for the customer.",
        backstory="You help freelancers ask for missing details without sounding difficult. You never suggest answers or assume defaults.",
        llm=llm, allow_delegation=False, verbose=False)
    writer = Agent(
        role="Client Email Writer",
        goal="Write a friendly, plain-language confirmation email wrapper for the customer.",
        backstory="You write short emails in simple English. You never invent requirements.",
        llm=llm, allow_delegation=False, verbose=False)
    t1 = Task(
        description=("Project: {project}\nCustomer: {customer}\n\nGaps (key | label | what the customer already wrote):\n{gaps}\n\n"
                     "Write exactly one question per gap, using the same key. Keep each under 30 words, in plain language. "
                     "If the customer already wrote something vague, refer to their words and ask what they mean exactly. "
                     "Do not suggest answers."),
        expected_output="A JSON object with a 'questions' list; each item has 'key' and 'question'.",
        agent=analyst, output_pydantic=QuestionSet)
    t2 = Task(
        description=("Write the wrapper of a confirmation email to {customer} about the project '{project}'. "
                     "Return a subject, a 2-sentence intro (thank them, say we want to confirm details before starting), "
                     "and a 1-2 sentence closing (ask them to reply to the numbered questions). "
                     "Do NOT list requirements or questions; the app adds them."),
        expected_output="A JSON object with 'subject', 'intro' and 'closing'.",
        agent=writer, context=[t1], output_pydantic=EmailParts)
    return Crew(agents=[analyst, writer], tasks=[t1, t2], process=Process.sequential, verbose=False)


def build_review_crew() -> Crew:
    llm = crew_llm()
    reviewer = Agent(
        role="Reply Reviewer",
        goal="Decide whether each answer in a customer's reply is clear enough to confirm, or ambiguous and needs the team.",
        backstory=("You are careful and strict with English and Hinglish replies. "
                   "'ok', 'sure', 'as you think', 'maybe', 'something like', 'haan theek hai', 'theek hai' are NOT clear answers. "
                   "Vague time phrases ('before the new year', 'ASAP', 'soon', 'quickly', 'end of the month', 'next week', "
                   "'in a few days', 'jaldi chahiye') and tentative Hinglish ('7 pages chalega', 'shayed', 'lagbhag', 'baad mein') "
                   "are always 'ambiguous'."),
        llm=llm, allow_delegation=False, verbose=False)
    t = Task(
        description=("Customer reply:\n{reply}\n\nOpen questions:\n{questions}\n\nProposed answers (key | value | quote):\n{proposals}\n\n"
                     "For each proposed answer return verdict 'clear' (two people would build the same thing) or 'ambiguous', "
                     "with a short reason. Mark vague time phrases ('before the new year', 'ASAP', 'soon', 'quickly', "
                     "'end of the month', 'next week', 'in a few days', 'jaldi chahiye') and tentative Hinglish ('chalega', "
                     "'shayed', 'thoda', 'baad mein') as 'ambiguous'. Set general_agreement_only to true if the reply "
                     "(e.g. 'ok sure', 'haan theek hai') gives no concrete specifics at all."),
        expected_output="A JSON object with 'verdicts' (key, verdict, reason), 'general_agreement_only' and 'note'.",
        agent=reviewer, output_pydantic=VerdictSet)
    return Crew(agents=[reviewer], tasks=[t], process=Process.sequential, verbose=False)


def write_email_parts(project: str, customer: str, gaps: list[dict]):
    """gaps: [{key,label,hint,value}] -> (QuestionSet, EmailParts)"""
    lines = "\n".join(f"{g['key']} | {g['label']} | {g.get('value') or '(nothing yet)'}" for g in gaps)
    out = build_email_crew().kickoff(inputs={"project": project, "customer": customer or "the customer", "gaps": lines})
    return _pyd(out, 0, QuestionSet), _pyd(out, 1, EmailParts)


def review_reply(reply: str, questions: str, proposals: str) -> VerdictSet:
    out = build_review_crew().kickoff(inputs={"reply": reply, "questions": questions or "(none)", "proposals": proposals or "(none)"})
    return _pyd(out, 0, VerdictSet)
