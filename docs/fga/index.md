# Authorization with OpenFGA (zeeb_fga)

`zeeb_fga` checks access against an [OpenFGA](https://openfga.dev) server:
relationship tuples such as "user 42 is an editor of document 7" live in
OpenFGA, and the application asks it whether a user holds a relation on an
object.

It is an optional extra, separate from `all`:

```bash
pip install "zeebpy[fga] @ git+https://github.com/zeeb-cloud/zeebpy.git"
```

`import zeeb_fga` works without the extra. Its names are loaded lazily, and
using `FGAClient` without the SDK raises an `ImportError` that names
`zeebpy[fga]`. Nothing else in zeebpy imports `zeeb_fga`, so `zeeb_api` and
`zeeb_orm` never load the OpenFGA SDK or its HTTP stack.

## Public names

| Name | What it is |
|---|---|
| `FGAClient` | The async client of one OpenFGA store |
| `FGAUnavailable` | The one error the client raises: no usable answer |
| `TupleKey` | A relationship tuple: `user`, `relation`, `object` |
| `CheckItem` | One check of a batch, answered under its `correlation_id` |
