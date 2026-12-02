from .permissions import is_donor_account


def donor_navigation(request):
    return {"is_donor_account": is_donor_account(request.user)}
