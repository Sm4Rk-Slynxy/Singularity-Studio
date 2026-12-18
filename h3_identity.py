"""Adapt OBVPM Director's role resolution to Studio's native H3 picture slots."""
import re

from vendor.obvpm_director.reference_roles import resolve_reference_roles
from vendor.obvpm_director.reference_bindings import reconcile_subject_references


ROLES = {
    "lead": ("character", "Lead"),
    "view": ("character", "Alternate view"),
    "second": ("character", "Second performer"),
    "environment": ("environment", "Setting"),
    "style": ("style", "Style"),
}
TAG = re.compile(r"<(Picture|Subject)\s+(\d+)>", re.I)


def _plain(value):
    return " ".join(TAG.sub("", str(value or "")).replace("<", "").replace(">", "").split())[:360]


def resolve(roles, count, notes="", descriptions=()):
    """Only user-designated references can define identity. Keep upload indices intact."""
    if not roles:
        return None
    if len(roles) != count or count > 4 or any(role not in ROLES for role in roles):
        raise ValueError("Choose one H3 Director role for each reference.")
    if roles.count("lead") != 1:
        raise ValueError("Choose exactly one primary face in H3 Director.")
    lead = roles.index("lead") + 1
    slots = list(range(1, count+1))
    overrides = {}
    for i, key in enumerate(roles, 1):
        kind, label = ROLES[key]
        if key == "view":
            label = f"Detail of Picture {lead}"
        overrides[str(i)] = {"role":kind, "label":label}
    subjects = [{"subject":1, "source_pictures":[lead]}]
    if "second" in roles:
        subjects.append({"subject":2, "source_pictures":[roles.index("second")+1]})
    context = {"picture_slots": slots, "reference_roles":{"user_overrides":overrides}}
    analysis = {"subjects":subjects}
    pictures = resolve_reference_roles(analysis, context)
    issues = reconcile_subject_references(analysis, context, pictures)
    owners = {s["subject"]:s["source_pictures"] for s in analysis["subjects"]}
    for sid, keys in ((1, {"lead","view"}), (2, {"second"})):
        if issues or owners.get(sid, []) != [i for i,r in enumerate(roles,1) if r in keys]:
            raise ValueError("Ambiguous character references. Check the primary face and alternate views.")

    def detail(i):
        return _plain(descriptions[i-1]) if i <= len(descriptions) else ""
    lines = [f"<Subject 1> is the lead performer from <Picture {lead}>."]
    identity = _plain(notes) or detail(lead)
    if identity:
        lines.append(identity)
    for pic in owners[1]:
        if pic != lead:
            lines.append(f"<Picture {pic}> shows another view of <Subject 1>. Keep the same person.")
    if 2 in owners:
        tags = " and ".join(f"<Picture {p}>" for p in owners[2])
        lines.append(f"<Subject 2> is the separate performer from {tags}. Keep both faces distinct.")
        if detail(owners[2][0]):
            lines.append(detail(owners[2][0]))
    for item in pictures:
        slot, role = item["picture"], item["role"]
        if role in ("environment","style"):
            purpose = "the setting" if role == "environment" else "lighting and color"
            lines.append(f"Use <Picture {slot}> only for {purpose}.")
    return {"primary":lead, "roles":list(roles), "definition":" ".join(lines),
            "summary":" · ".join(f"P{i} {ROLES[key][1]}" for i,key in enumerate(roles,1))}


def apply(prompt, plan, chained=False, motion=False):
    """Reassert the same subject and retention blocks after optional AI refinement."""
    if not plan:
        return prompt
    face = f"<Picture {plan['primary']}>"
    definition = "subject_definitions: " + plan["definition"]
    keep = (f"retention_analysis: <Subject 1> (appears throughout): fully_preserved - "
            f"preserve the facial proportions, hairline and distinctive features of {face} "
            "through changes of angle, expression and lighting. Keep clothing and accessories consistent.")
    if "second" in plan["roles"]:
        keep += f" <Subject 2>: fully_preserved - match <Picture {plan['roles'].index('second')+1}>."
    if chained:
        keep += " Continue pose and motion from the preceding frames. Use the original photos for identity."
    if motion:
        keep += " Use <Video 1> only for blocking and movement."
    # The optional text model can rewrite a full prompt. Do not let it reassign
    # subjects, or allow the old generic template to call all pictures one face.
    body = re.sub(r"(?ims)^[ \t]*(?:subject_definitions|retention_analysis):.*?"
                  r"(?=^[ \t]*(?:summary|retention_analysis|detailed_description|overall_soundscape|non_diegetic_music):|\Z)",
                  "", prompt).strip()
    body = re.sub(r"(identity and look of )<Picture \d+>(?:, <Picture \d+>)*", r"\g<1>"+face, body)
    body = body.replace("exact medium-full framing of <Picture 1>", "existing medium-full framing")
    if re.search(r"(?im)^detailed_description:", body):
        body = re.sub(r"(?im)^detailed_description:", lambda m: keep+"\n\n"+m[0], body, count=1)
    else:
        body = keep+"\n\n"+body
    return definition+"\n\n"+body


def validate(prompt, plan, count):
    if not plan:
        return
    if len(plan["roles"]) != count or not 1 <= plan["primary"] <= count:
        raise ValueError("The H3 picture list has changed. Check character references before rendering.")
    allowed = {"picture":count, "subject":2 if "second" in plan["roles"] else 1}
    for kind, number in TAG.findall(prompt):
        if not 1 <= int(number) <= allowed[kind.lower()]:
            raise ValueError(f"Unassigned <{kind} {number}> in the shot prompt. Check its reference tags.")
    if not prompt.startswith("subject_definitions: "+plan["definition"]):
        raise ValueError("The H3 reference definition is missing from this shot.")

def bind(shot, plan, count, motion=False):
    if plan:
        prompt = apply(shot["prompt"], plan, shot.get("start_source") == "prev_lastframe", motion)
        validate(prompt, plan, count)
        shot["reference_plan"] = plan
        shot["prompt"] = prompt


def bind_timeline(timeline, plan, count, motion=False):
    for shot in timeline:
        bind(shot, plan, count, motion)
