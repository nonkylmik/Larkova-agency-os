"""Authentication and authorization errors."""

from app.core.errors import AppError


class UnauthorizedError(AppError):
    status_code = 401
    code = "unauthorized"

    def __init__(self) -> None:
        super().__init__("Authentication required.")


class InvalidCredentialsError(AppError):
    status_code = 401
    code = "invalid_credentials"

    def __init__(self) -> None:
        # Identical for unknown email, wrong password, disabled account and rate limiting.
        super().__init__("Invalid email or password.")


class CsrfError(AppError):
    status_code = 403
    code = "csrf_failed"

    def __init__(self) -> None:
        super().__init__("CSRF validation failed.")


class ForbiddenError(AppError):
    status_code = 403
    code = "forbidden"

    def __init__(self, message: str = "You do not have permission to perform this action.") -> None:
        super().__init__(message)


class InvalidSetupLinkError(AppError):
    status_code = 400
    code = "invalid_setup_link"

    def __init__(self) -> None:
        super().__init__("This setup link is invalid or has expired.")


class PasswordPolicyError(AppError):
    status_code = 422
    code = "password_policy"


class InvalidPasswordError(AppError):
    status_code = 400
    code = "invalid_password"

    def __init__(self) -> None:
        super().__init__("The current password is incorrect.")
