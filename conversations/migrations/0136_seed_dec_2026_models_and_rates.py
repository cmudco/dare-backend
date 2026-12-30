from django.db import migrations

# Prices and capabilities from the providers' pages, 2026-12-31:
# https://platform.claude.com/docs/en/models/overview
# https://developers.openai.com/api/docs/pricing
# https://aistudio.google.com/docs/pricing
#
# supports_effort stays False on the GPT rows, as on every GPT row before them.
NEW_MODELS = {
    "claude-opus-5-6": {
        "name": "Claude Opus 5.6",
        "provider": "claude",
        "description": "Anthropic's Opus model for long-running coding and knowledge work.",
        "tier": "premium",
        "is_reasoning": True,
        "reasoning_level": "cost_predictable",
        "supports_vision": True,
        "supports_temperature": False,
        "supports_effort": True,
        "supports_adaptive_thinking": True,
        "default_effort": "medium",
        "default_adaptive_thinking_enabled": True,
        "max_input_tokens": 1_000_000,
        "input_token_rate_per_million": "4.00",
        "output_token_rate_per_million": "20.00",
        "cached_input_token_rate_per_million": "0.2000",
    },
    "claude-sonnet-5-6": {
        "name": "Claude Sonnet 5.6",
        "provider": "claude",
        "description": "Anthropic's best combination of speed and intelligence.",
        "tier": "advanced",
        "is_reasoning": True,
        "reasoning_level": "cost_predictable",
        "supports_vision": True,
        "supports_temperature": False,
        "supports_effort": True,
        "supports_adaptive_thinking": True,
        "default_effort": "medium",
        "default_adaptive_thinking_enabled": True,
        "max_input_tokens": 1_000_000,
        "input_token_rate_per_million": "2.00",
        "output_token_rate_per_million": "10.00",
        "cached_input_token_rate_per_million": "0.1000",
    },
    "gpt-6.3-astra": {
        "name": "GPT-6.3 Astra",
        "provider": "openai",
        "description": "OpenAI's flagship model for complex coding, design and research.",
        "tier": "premium",
        "is_reasoning": True,
        "reasoning_level": "cost_unconstrained",
        "supports_vision": True,
        "supports_temperature": False,
        "supports_effort": False,
        "supports_adaptive_thinking": False,
        "max_input_tokens": 922_000,
        "input_token_rate_per_million": "8.00",
        "output_token_rate_per_million": "40.00",
        "cached_input_token_rate_per_million": "0.4000",
    },
    "gpt-6.2-sol": {
        "name": "GPT-6.2 Sol",
        "provider": "openai",
        "description": "OpenAI's model for everyday work, balancing intelligence and cost.",
        "tier": "advanced",
        "is_reasoning": True,
        "reasoning_level": "cost_predictable",
        "supports_vision": True,
        "supports_temperature": False,
        "supports_effort": False,
        "supports_adaptive_thinking": False,
        "max_input_tokens": 922_000,
        "input_token_rate_per_million": "2.00",
        "output_token_rate_per_million": "10.00",
        "cached_input_token_rate_per_million": "0.1000",
    },
    "gemini-helium": {
        "name": "Gemini Helium",
        "provider": "gemini",
        "description": "Google's fast, efficient model for everyday coding and agentic work.",
        "tier": "advanced",
        "is_reasoning": True,
        "reasoning_level": "cost_predictable",
        "supports_vision": True,
        "supports_temperature": True,
        "supports_effort": True,
        "default_effort": "high",
        "max_effort": "xhigh",
        "max_input_tokens": 1_048_576,
        "input_token_rate_per_million": "1.50",
        "output_token_rate_per_million": "7.50",
        "cached_input_token_rate_per_million": "0.0750",
    },
}

RATE_FIELDS = (
    "input_token_rate_per_million",
    "output_token_rate_per_million",
    "cached_input_token_rate_per_million",
)

# Introductory prices that ended: Carbon on 2026-11-30, 3.8 Flash on 2026-12-31, and
# GPT-5.6 Sol's promotion. Google answers Argon as Carbon, 3.7 Flash and 2.5 Pro as
# 3.8 Flash, and 3.5 Flash as 3.6 Flash (which costs the same as 3.8), so those cost
# what they run as.
NEW_RATES = {
    "gemini-4-carbon": ("4.00", "20.00", "0.2000"),
    "gemini-4-argon": ("4.00", "20.00", "0.2000"),
    "gemini-3.8-flash": ("1.50", "7.50", "0.1500"),
    "gemini-3.7-flash": ("1.50", "7.50", "0.1500"),
    "gemini-3.5-flash": ("1.50", "7.50", "0.1500"),
    "gemini-2.5-pro": ("1.50", "7.50", "0.1500"),
    "gpt-5.6-sol": ("5.00", "30.00", "0.5000"),
}


def seed(apps, schema_editor):
    """Add the models; a row an admin already made keeps all but its rates."""
    LLM = apps.get_model("conversations", "LLM")
    for identifier, fields in NEW_MODELS.items():
        LLM.objects.update_or_create(
            identifier=identifier,
            defaults={field: fields[field] for field in RATE_FIELDS},
            create_defaults=fields,
        )
    for identifier, rates in NEW_RATES.items():
        LLM.objects.filter(identifier=identifier).update(
            **dict(zip(RATE_FIELDS, rates))
        )


class Migration(migrations.Migration):
    dependencies = [
        ("conversations", "0135_calls_without_arguments"),
    ]

    operations = [
        # Reverse is a no-op: rolling back must not restore a wrong price or drop a
        # model that chats already use.
        migrations.RunPython(seed, migrations.RunPython.noop),
    ]
