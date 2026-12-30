"""
DARE Tools constants.
"""


class ExecutionStatus:
    """Status of a tool execution."""

    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"

    @classmethod
    def choices(cls):
        return [
            (cls.PENDING, "Pending"),
            (cls.RUNNING, "Running"),
            (cls.COMPLETED, "Completed"),
            (cls.FAILED, "Failed"),
        ]
