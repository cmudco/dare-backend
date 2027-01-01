def mask_email(email: str) -> str:
    """An address people can recognise but not write to: ``j***e@example.edu``."""
    local, _, domain = email.partition("@")
    masked = f"{local[:1]}***" if len(local) <= 2 else f"{local[0]}***{local[-1]}"
    return f"{masked}@{domain}" if domain else masked
