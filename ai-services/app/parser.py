"""
Parsing strutturato del testo CV tramite OpenAI o Anthropic.
Provider selezionabile via variabile d'ambiente AI_PROVIDER.
"""
import json
from openai import AsyncOpenAI
from anthropic import AsyncAnthropic

# ── Schema condiviso ──────────────────────────────────────────────────────────
# Nota: i campi "confidence" e "skills_used" sono stati rimossi dallo schema.
# Non vengono mai usati dal diff engine del backend e generavano token di output inutili
# (+30-40% latenza). Il modello rimane gpt-4o/claude-sonnet per massima fedeltà.

# Proprietà condivise riutilizzate da entrambi i provider
_CV_SCHEMA_PROPERTIES = {
    "profile": {
        "type": "object",
        "properties": {
            "full_name":  {"type": ["string", "null"]},
            "title":      {"type": ["string", "null"]},
            "summary":    {"type": ["string", "null"]},
            "phone":      {"type": ["string", "null"]},
            "email":      {"type": ["string", "null"]},
            "location":   {"type": ["string", "null"]},
            "linkedin":   {"type": ["string", "null"]},
        },
        "required": ["full_name", "title", "summary", "phone", "email", "location", "linkedin"],
        "additionalProperties": False,
    },
    "skills": {
        "type": "array",
        "items": {
            "type": "object",
            "properties": {
                "name":     {"type": "string"},
                "level":    {"type": ["string", "null"]},  # BASE | INTERMEDIO | AVANZATO | ESPERTO
                "category": {"type": ["string", "null"]},  # TECNICA | SOFT | LINGUISTICA
            },
            "required": ["name", "level", "category"],
            "additionalProperties": False,
        },
    },
    "experiences": {
        "type": "array",
        "items": {
            "type": "object",
            "properties": {
                "company":     {"type": "string"},
                "role":        {"type": "string"},
                "start_date":  {"type": ["string", "null"]},
                "end_date":    {"type": ["string", "null"]},
                "is_current":  {"type": "boolean"},
                "description": {"type": ["string", "null"]},
                "activities":  {"type": ["string", "null"]},
            },
            "required": ["company", "role", "start_date", "end_date", "is_current", "description", "activities"],
            "additionalProperties": False,
        },
    },
    "educations": {
        "type": "array",
        "items": {
            "type": "object",
            "properties": {
                "institution":     {"type": "string"},
                "degree_type":     {"type": ["string", "null"]},
                "field_of_study":  {"type": ["string", "null"]},
                "graduation_year": {"type": ["number", "null"]},
                "grade":           {"type": ["string", "null"]},
            },
            "required": ["institution", "degree_type", "field_of_study", "graduation_year", "grade"],
            "additionalProperties": False,
        },
    },
    "certifications": {
        "type": "array",
        "items": {
            "type": "object",
            "properties": {
                "name":           {"type": "string"},
                "issuing_org":    {"type": ["string", "null"]},
                "issue_date":     {"type": ["string", "null"]},
                "expiry_date":    {"type": ["string", "null"]},
                "credential_url": {"type": ["string", "null"]},
            },
            "required": ["name", "issuing_org", "issue_date", "expiry_date", "credential_url"],
            "additionalProperties": False,
        },
    },
    "languages": {
        "type": "array",
        "items": {
            "type": "object",
            "properties": {
                "language_name": {"type": "string"},
                "level":         {"type": ["string", "null"]},  # A1..C2 | MADRELINGUA
            },
            "required": ["language_name", "level"],
            "additionalProperties": False,
        },
    },
}

_CV_SCHEMA_REQUIRED = ["profile", "skills", "experiences", "educations", "certifications", "languages"]

# ── OpenAI: response_format JSON schema ───────────────────────────────────────
CV_EXTRACTION_SCHEMA = {
    "type": "json_schema",
    "json_schema": {
        "name": "cv_extraction",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": _CV_SCHEMA_PROPERTIES,
            "required": _CV_SCHEMA_REQUIRED,
            "additionalProperties": False,
        },
    },
}

# ── Anthropic: tool definition (forced tool use per structured output) ─────────
CV_EXTRACTION_TOOL = {
    "name": "cv_extraction",
    "description": "Estrai tutti i dati strutturati dal curriculum vitae fornito.",
    "input_schema": {
        "type": "object",
        "properties": _CV_SCHEMA_PROPERTIES,
        "required": _CV_SCHEMA_REQUIRED,
    },
}

# ── System prompt condiviso ───────────────────────────────────────────────────
SYSTEM_PROMPT = """
Sei un assistente specializzato nell'estrazione strutturata di dati da curriculum vitae.
Analizza il testo del CV fornito ed estrai tutte le informazioni disponibili nel formato JSON richiesto.

Regole generali:
- Usa null per informazioni non presenti nel CV, non inventare dati
- Per le date usa formato ISO: "YYYY-MM-DD" o "YYYY-MM" se il giorno è sconosciuto
- Per skill level: BASE, INTERMEDIO, AVANZATO, ESPERTO (scegli il più appropriato dal contesto)
- Per skill category: TECNICA (software, linguaggi, framework), SOFT (comunicazione, leadership), LINGUISTICA (lingue)
- Per language level CEFR: A1, A2, B1, B2, C1, C2, MADRELINGUA

Regola CRITICA per le competenze (skills):
- Estrai ESATTAMENTE 15 competenze (o meno se nel CV ne sono presenti meno di 15)
- Seleziona le competenze che ricorrono più frequentemente nel CV e che meglio caratterizzano il profilo
- Dai priorità a: linguaggi di programmazione, framework, piattaforme, tool chiave, metodologie principali
- Escludi competenze banali, generiche o non rilevanti (es. "Microsoft Office", "email", "Internet")
- Usa il nome più breve e canonico (es. "REST" non "RESTful Web Services", "SQL" non "SQL Databases")
- Rispetta esattamente la stessa ortografia/maiuscolo del testo originale del CV

Regola CRITICA per le esperienze/referenze — campo description e activities:
- Copia il testo ESATTAMENTE come appare nel CV, parola per parola, senza omettere nulla
- NON riassumere, NON sintetizzare, NON parafrasare, NON accorciare
- Se il CV descrive un progetto in 10 righe, il campo description deve contenere tutte e 10 le righe
- Preserva elenchi puntati, attività, tecnologie, contesto del progetto esattamente come scritti
- La fedeltà al testo originale è più importante della brevità
- Campo activities: copia le attività/responsabilità specifiche esattamente come scritte nel CV
""".strip()


# ── Provider implementations ──────────────────────────────────────────────────

async def parse_with_openai(cv_text: str, api_key: str, model: str = "gpt-4o") -> dict:
    client = AsyncOpenAI(api_key=api_key)
    response = await client.chat.completions.create(
        model=model,
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user",   "content": f"Estrai i dati dal seguente CV:\n\n{cv_text[:12000]}"},
        ],
        response_format=CV_EXTRACTION_SCHEMA,
        temperature=0.1,
        timeout=60,
    )
    return json.loads(response.choices[0].message.content)


async def parse_with_anthropic(cv_text: str, api_key: str, model: str = "claude-sonnet-4-6") -> dict:
    client = AsyncAnthropic(api_key=api_key)
    response = await client.messages.create(
        model=model,
        max_tokens=4096,
        system=SYSTEM_PROMPT,
        messages=[
            {"role": "user", "content": f"Estrai i dati dal seguente CV:\n\n{cv_text[:12000]}"},
        ],
        tools=[CV_EXTRACTION_TOOL],
        tool_choice={"type": "tool", "name": "cv_extraction"},
        timeout=60,
    )
    # Con tool_choice forzato, content[0] è sempre un ToolUseBlock
    return response.content[0].input


# ── Public dispatcher ─────────────────────────────────────────────────────────

async def parse_cv_text(
    cv_text: str,
    provider: str = "openai",
    openai_api_key: str = "",
    openai_model: str = "gpt-4o",
    anthropic_api_key: str = "",
    anthropic_model: str = "claude-sonnet-4-6",
) -> dict:
    if provider == "anthropic":
        return await parse_with_anthropic(cv_text, anthropic_api_key, anthropic_model)
    return await parse_with_openai(cv_text, openai_api_key, openai_model)
