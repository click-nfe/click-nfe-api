from app.services import exporter_context as ctx


def test_review_follows_identity_across_reordering_and_removal():
    def item(code):
        return {"exporter_code": code, "exporter": {"code": code, "name": code, "country_code": "1600",
                "country_name": "China", "address": {"logradouro": "X" * 61}}}
    rows = [item("OPE_5")] * 4 + [item("OPE_8")] * 16
    edits = {"code:OPE_8": {"address.street": "Rua do segundo exportador"}}
    def resolve(items):
        return ctx.resolve_groups(ctx.raw_groups({"items": items}), edits, lambda _: None)
    blocks = resolve(rows)
    assert [blocks[k]["item_count"] for k in ("code:OPE_5", "code:OPE_8")] == [4, 16]
    assert "address.street" in blocks["code:OPE_5"]["issues"]
    assert blocks["code:OPE_8"]["issues"] == {}
    assert resolve(rows[::-1]) == blocks
    assert set(resolve(rows[:4])) == {"code:OPE_5"}
    separated = resolve(rows + [{}])
    assert "identity" in separated["single:default"]["issues"]
    assert not separated["single:default"]["supplier"]["name"]
