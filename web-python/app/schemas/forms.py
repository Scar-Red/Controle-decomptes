def form_contract(*required: str, optional: tuple[str, ...] = (),
                  files: tuple[str, ...] = (), required_files: tuple[str, ...] = ()) -> dict:
    """Describe a browser form in OpenAPI. Runtime validation stays in the controller and its services."""
    fields = {name: {"type": "string"} for name in ("csrf_token", *required, *optional)}
    fields.update({name: {"type": "string", "format": "binary"} for name in (*files, *required_files)})
    media_type = "multipart/form-data" if files or required_files else "application/x-www-form-urlencoded"
    schema = {"type": "object", "required": ["csrf_token", *required, *required_files], "properties": fields}
    return {"requestBody": {"required": True, "content": {media_type: {"schema": schema}}}}
