from . import context


class RequestContextMiddleware:
    """Pone un id a cada petición (o respeta X-Request-ID) y guarda el bearer token para reenviarlo a aduana."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        rid = request.headers.get("X-Request-ID") or context.new_request_id()
        auth = request.headers.get("Authorization", "")
        token = auth[7:].strip() if auth[:7].lower() == "bearer " else None
        tokens = (context.request_id.set(rid), context.user_token.set(token), context.user_sub.set(None))
        try:
            response = self.get_response(request)
        finally:
            context.user_sub.reset(tokens[2])
            context.user_token.reset(tokens[1])
            context.request_id.reset(tokens[0])
        response["X-Request-ID"] = rid
        return response
