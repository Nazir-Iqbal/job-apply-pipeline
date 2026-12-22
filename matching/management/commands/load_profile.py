import json
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from matching.models import Answer, CandidateProfile, ResumeVariant

# Known resume versions; any other Nazir_Iqbal_Resume_<Name>.pdf is loaded with a generic focus.
KNOWN = {
    "ai_engineer": ("AI Engineer", "Python AI engineer roles: LLMs, RAG, GenAI"),
    "backend_engineer": ("Backend Engineer", "Python backend roles: Django, FastAPI, distributed"),
    "data_platform_engineer": ("Data & Platform Engineer", "data platform, Spark, Airflow roles"),
}
PREFIX = "Nazir_Iqbal_Resume_"


class Command(BaseCommand):
    help = "Load profile.json, answers.json and resume PDFs from the private resumes/ folder."

    def add_arguments(self, parser):
        parser.add_argument("--dir", default=str(settings.PRIVATE_DIR))

    @transaction.atomic
    def handle(self, *args, **opts):
        folder = Path(opts["dir"])
        if not (folder / "profile.json").exists():
            raise CommandError(f"{folder / 'profile.json'} not found")

        profile = json.loads((folder / "profile.json").read_text())
        CandidateProfile.objects.all().delete()
        CandidateProfile.objects.create(data=profile)

        answers = json.loads((folder / "answers.json").read_text())["answers"]
        for position, a in enumerate(answers):
            Answer.objects.update_or_create(
                key=a["key"],
                defaults={
                    "label": a["label"],
                    "answer": a["answer"],
                    "patterns": a["patterns"],
                    "position": position,
                },
            )
        Answer.objects.exclude(key__in=[a["key"] for a in answers]).delete()

        found = []
        for pdf in sorted(folder.glob(f"{PREFIX}*.pdf")):
            key = pdf.stem.removeprefix(PREFIX).lower()
            title, focus = KNOWN.get(key, (key.replace("_", " ").title(), "general roles"))
            ResumeVariant.objects.update_or_create(
                key=key,
                defaults={
                    "title": title,
                    "focus": focus,
                    "pdf_path": str(pdf.relative_to(settings.BASE_DIR)),
                    "active": True,
                },
            )
            found.append(key)
        if not found:
            raise CommandError(f"No {PREFIX}*.pdf files in {folder}")
        ResumeVariant.objects.exclude(key__in=found).update(active=False)
        default = settings.DEFAULT_RESUME_VARIANT
        ResumeVariant.objects.update(is_default=False)
        ResumeVariant.objects.filter(key=default if default in found else found[0]).update(
            is_default=True
        )

        empty = [a["label"] for a in answers if not a["answer"]]
        self.stdout.write(
            self.style.SUCCESS(
                f"Profile loaded; {len(answers)} answers; resumes: {', '.join(found)}"
            )
        )
        if empty:
            self.stdout.write(self.style.WARNING(f"No answer yet for: {', '.join(empty)}"))
