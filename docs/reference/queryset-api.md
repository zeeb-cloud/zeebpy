# QuerySet API Reference

Complete reference for QuerySet methods.

## Creating QuerySets

```python
# From model's objects manager
queryset = User.objects.all()

# Chain methods
queryset = User.objects.filter(is_active=True).order_by("-created_at")
```

---

## Filtering Methods

### filter(\*\*kwargs)

Returns objects matching conditions.

```python
# Single condition
users = await User.objects.filter(is_active=True).all()

# Multiple conditions (AND)
users = await User.objects.filter(is_active=True, role="admin").all()

# Chained filters (AND)
users = await User.objects.filter(is_active=True).filter(role="admin").all()
```

Across a multi-valued relation (reverse ForeignKey, ManyToMany) the
conditions of one `filter()` call refer to the same related row, while each
chained `filter()` gets its own JOIN: `filter(tags__name="a").filter(tags__name="b")`
returns objects tagged both `a` and `b`.

### exclude(\*\*kwargs)

Returns objects NOT matching conditions.

```python
# Exclude inactive
users = await User.objects.exclude(is_active=False).all()

# Combine with filter
users = await User.objects.filter(role="user").exclude(is_banned=True).all()
```

Semantics: `exclude(a, b)` removes rows matching `a AND b`; rows where
a compared column is NULL are kept (`exclude(age=30)` keeps `age IS NULL`);
across a reverse ForeignKey / ManyToMany, objects with *any* matching related
row are removed and objects without related rows are kept
(`pk NOT IN (SELECT ...)`). `filter(~Q(...))` behaves the same way.

### none()

Return a QuerySet guaranteed to match nothing.

```python
# An owner-scoped get_queryset() for an anonymous caller
def get_queryset(self):
    user = getattr(self.request.state, "user", None)
    if user is None:
        return Article.objects.none()
    return Article.objects.filter(owner_id=user.id)
```

Use this rather than filtering on a sentinel value. On a nullable column,
`filter(owner_id=None)` matches every **unowned** row — the opposite of what
"this caller sees nothing" means.

Chaining stays sound: the empty marker survives cloning, so
`.none().filter(...)` is still empty.

### filter(Q(...))

Complex queries with Q objects.

```python
from zeeb_orm import Q

# OR condition
users = await User.objects.filter(
    Q(role="admin") | Q(role="moderator")
).all()

# AND condition
users = await User.objects.filter(
    Q(is_active=True) & Q(email_verified=True)
).all()

# NOT condition
users = await User.objects.filter(~Q(is_banned=True)).all()

# Complex
users = await User.objects.filter(
    Q(is_active=True) & (Q(role="admin") | Q(role="moderator"))
).all()
```

---

## Field Lookups

Use `field__lookup=value` syntax:

| Lookup | Description | Example |
|--------|-------------|---------|
| `exact` | Exact match (default) | `name__exact="John"` |
| `iexact` | Case-insensitive exact | `name__iexact="john"` |
| `contains` | Contains substring | `name__contains="oh"` |
| `icontains` | Case-insensitive contains | `name__icontains="OH"` |
| `startswith` | Starts with | `name__startswith="J"` |
| `istartswith` | Case-insensitive starts with | `name__istartswith="j"` |
| `endswith` | Ends with | `name__endswith="n"` |
| `iendswith` | Case-insensitive ends with | `name__iendswith="N"` |
| `in` | In list | `status__in=["active", "pending"]` |
| `gt` | Greater than | `age__gt=18` |
| `gte` | Greater than or equal | `age__gte=18` |
| `lt` | Less than | `age__lt=65` |
| `lte` | Less than or equal | `age__lte=65` |
| `range` | Between range | `age__range=(18, 65)` |
| `isnull` | Is NULL | `deleted_at__isnull=True` |
| `date` | Date part | `created_at__date="2024-01-15"` |
| `year` | Year part | `created_at__year=2024` |
| `month` | Month part | `created_at__month=1` |
| `day` | Day part | `created_at__day=15` |
| `week_day` | Day of week | `created_at__week_day=1` |
| `regex` / `iregex` | Regular expression match | `code__regex=r"^[A-Z]"` |

String lookups (`iexact`, `contains`, `startswith`, `endswith` and the `i`
variants) match their value literally — `%` and `_` are escaped on every
backend.

`regex`/`iregex` must not receive untrusted patterns: on SQLite they run
Python's `re` inside the query, and a pathological pattern can stall the
process (ReDoS).

### Examples

```python
# Numeric
products = await Product.objects.filter(price__gte=100, price__lte=500).all()

# String
users = await User.objects.filter(email__icontains="@gmail.com").all()

# Date
posts = await Post.objects.filter(created_at__year=2024).all()

# List
orders = await Order.objects.filter(status__in=["pending", "processing"]).all()

# NULL
profiles = await Profile.objects.filter(bio__isnull=False).all()
```

---

## Retrieval Methods

### all()

Execute query and return all results as list.

```python
users = await User.objects.all()
users = await User.objects.filter(is_active=True).all()
```

### get(\*\*kwargs)

Return single object or raise exception.

```python
user = await User.objects.get(id=1)
user = await User.objects.get(email="user@example.com")
```

Raises:
- `DoesNotExist` - No matching object
- `MultipleObjectsReturned` - Multiple matches

### first()

Return first object or None.

```python
user = await User.objects.filter(is_active=True).order_by("created_at").first()
```

### last()

Return last object or None. Reverses the effective ordering (explicit
`order_by`, then `Meta.ordering`, then the primary key), so it is
deterministic and mirror-images `first()` even on unordered querysets.

An aggregation (a queryset with an aggregate annotation) ignores
`Meta.ordering`. Unordered, it falls back to the primary key only when grouped
by it; otherwise `first()` and `last()` raise `TypeError` asking for an
explicit `order_by()` rather than return an arbitrary group.

```python
user = await User.objects.order_by("created_at").last()
```

### exists()

Return True if any results exist.

```python
has_admins = await User.objects.filter(role="admin").exists()
```

It asks for one row and reads none of the model's columns (`SELECT 1 ... LIMIT
1`), and skips the ordering and `prefetch_related()`. The columns stay where they
decide which rows there are (an aggregation, a union, an offset into `distinct()`
rows), and with `select_for_update()`, which locks the row it finds.

### count()

Return count of results.

```python
total = await User.objects.count()
active = await User.objects.filter(is_active=True).count()

# Counts exactly what the queryset yields
page = await User.objects.order_by("id")[:20].count()          # at most 20
tagged = await Post.objects.filter(tags__name="x").distinct().count()
busy = await Author.objects.annotate(n=Count("posts")).filter(n__gt=5).count()
```

A slice, `distinct()` or an aggregate annotation makes `count()` count over
the full query as a subquery; a plain filtered queryset uses a single
`SELECT count(*) ... WHERE ...`. An already evaluated queryset answers from
its result cache without a query.

---

## Ordering Methods

### order_by(\*fields)

Order results by fields.

```python
# Ascending
users = await User.objects.order_by("created_at").all()

# Descending (prefix with -)
users = await User.objects.order_by("-created_at").all()

# Multiple fields
users = await User.objects.order_by("role", "-created_at").all()

# A ForeignKey name sorts by its FK column; "pk" by the primary key
posts = await Post.objects.order_by("author", "-pk").all()

# No arguments: no ORDER BY at all (Meta.ordering no longer applies)
users = await User.objects.order_by().all()
```

An explicit `order_by()` replaces `Meta.ordering`. Every name — in
`order_by()` and in `Meta.ordering` — must resolve to a field, an annotation,
a `__` path or a datetime transform; an unknown name raises `FieldError`
when the query is built.

`Meta.ordering` is not applied to an aggregation (a query with an aggregate
annotation, hence a `GROUP BY`): it would sort by columns that are neither
grouped nor aggregated. Nor is it applied to a `distinct()` query that does not
select every column it names. An explicit `order_by()` is always compiled as
written: in an aggregation it must name grouped fields or aggregates, in a
distinct query selected fields, or PostgreSQL refuses it — an ungrouped
column is not added to the `GROUP BY` for you.

### order_by with F expressions

```python
from zeeb_orm import F

# Order by expression
products = await Product.objects.annotate(
    profit=F("price") - F("cost")
).order_by("-profit").all()
```

---

## Slicing Methods

### \[start:end\]

Slice results (LIMIT/OFFSET).

```python
# First 10
users = await User.objects.all()[:10]

# Skip 10, take 10
users = await User.objects.all()[10:20]

# Single item by index
user = await User.objects.order_by("created_at").all()[0]
```

### Limit and offset

There are no `limit()` / `offset()` methods — use slicing, which compiles to
`LIMIT`/`OFFSET`:

```python
users = await User.objects.all()[:10]        # LIMIT 10
users = await User.objects.all()[10:20]      # LIMIT 10 OFFSET 10
```

---

## Annotation Methods

### annotate(\*\*kwargs)

Add computed fields.

```python
from zeeb_orm import Count, Sum, Avg, F

# Aggregate
users = await User.objects.annotate(
    post_count=Count("posts")
).all()

# Expression
products = await Product.objects.annotate(
    profit=F("price") - F("cost")
).all()

# Access annotation
for product in products:
    print(product.profit)
```

Values must be expressions; `annotate(x="price * 2")` raises `TypeError`
(a string is never interpreted as SQL). The same holds for `aggregate()`.

An aggregate annotation adds a `GROUP BY` covering everything selected outside
an aggregate: the `values()` fields (else the primary key and the primary key
of each `select_related()` join), every non-aggregate annotation that reads
a column, and every column an aggregate annotation reads outside its aggregate
functions (the `tool` of `Case(When(tool="x", then=Sum("cost")))`; a
`filter=Q(...)` condition is inside the aggregate and adds no grouping). The
model's `Meta.ordering` is then left out of the query; use an explicit
`order_by()` on grouped fields or aggregates.

### aggregate(\*\*kwargs)

Return aggregated values (dict, not queryset).

```python
from zeeb_orm import Count, Sum, Avg, Max, Min

result = await Product.objects.aggregate(
    total=Sum("price"),
    average=Avg("price"),
    count=Count("id"),
    highest=Max("price"),
    lowest=Min("price"),
)
# {'total': 5000, 'average': 50, 'count': 100, 'highest': 200, 'lowest': 10}
```

A sliced, `distinct()` or aggregating queryset, or one whose annotation the
aggregates read, is aggregated over its own query as a subquery: `qs.order_by("price")[:10].aggregate(Sum("price"))` sums those
ten rows, and `qs.values("category").annotate(n=Count("id")).aggregate(Max("n"))`
aggregates the annotation. Over a subquery an aggregate reads the columns and
annotations the query selects and cannot traverse relations (`FieldError`).

---

## Value Methods

### values(\*fields)

Return dictionaries instead of model instances.

```python
# All fields
users = await User.objects.values().all()
# [{'id': 1, 'name': 'John', 'email': '...'}, ...]

# Specific fields
users = await User.objects.values("id", "name").all()
# [{'id': 1, 'name': 'John'}, ...]
```

Without fields every annotation is included. With fields: the annotations
they name, plus every annotation added by a later `annotate()`. An
aggregation keeps the grouping it had when the aggregate was annotated, so
`values("team").annotate(n=Count("id")).values("n")` is still one row per
team, and `annotate(n=Count("posts")).values("name", "n")` one row per object.

### values_list(\*fields, flat=False)

Return tuples instead of dictionaries. With no fields, every model field
is returned in declaration order (relation fields as their `<name>_id`
column). `flat=True` requires exactly one field and yields each row's first
value. Annotations follow the `values()` rules; those not named come after
the fields, in annotation order: `values_list("team").annotate(n=Count("id"))`
yields `("red", 3)`. The last of `values()`/`values_list()` decides the row
type.

```python
# Tuples
users = await User.objects.values_list("id", "name").all()
# [(1, 'John'), (2, 'Jane'), ...]

# Flat list (single field)
ids = await User.objects.values_list("id", flat=True).all()
# [1, 2, 3, ...]
```

---

## Field Selection Methods

### only(\*fields)

Load only the specified fields (plus PK, which is always included). The query
selects them in the order the model declares them, whatever order they are named
in, so the same fields always give the same SQL.

```python
# Load only name and email
users = await User.objects.only("name", "email").all()
```

### defer(\*fields)

Load all fields except the specified ones (PK is never deferred).

```python
# Load everything except the large content field
articles = await Article.objects.defer("content").all()
```

---

## Relationship Methods

### select_related(\*fields)

Join related objects (foreign keys).

```python
# Single relation
posts = await Post.objects.select_related("author").all()
for post in posts:
    print(post.author.name)  # No additional query

# Multiple relations
posts = await Post.objects.select_related("author", "category").all()

# Nested relations
comments = await Comment.objects.select_related("post__author").all()
```

### prefetch_related(\*fields)

Prefetch related objects (many-to-many, reverse foreign keys).

```python
# Prefetch many-to-many
posts = await Post.objects.prefetch_related("tags").all()
for post in posts:
    for tag in post.tags:  # No additional query
        print(tag.name)

# Prefetch reverse relation
users = await User.objects.prefetch_related("posts").all()
for user in users:
    for post in user.posts:  # No additional query
        print(post.title)

# Nested lookups: one query per level
authors = await Author.objects.prefetch_related("posts__comments")
```

A prefetched to-many accessor is the list of related objects **and** still
answers the related manager API from it: `await user.posts.all()`,
`await user.posts.count()` and `await user.posts.exists()` run no query.
`filter()`, `order_by()` and other refinements query the database, and a
write through it (`add`, `remove`, `clear`, `set`, `create`) drops the
prefetched list so the next access reads fresh data. A forward ForeignKey is
cached on the instance (`post.author` returns the object).

`Prefetch("posts", queryset=..., to_attr="recent")` stores a plain list under
`recent` and leaves the accessor untouched. Levels shared by several lookups
(`"posts"`, `"posts__comments"`, `"posts__tags"`) are fetched once, and objects
`select_related()` already loaded are reused. An unknown name at any level
raises `FieldError`.

To prefetch onto a list of instances you already hold, call
`await prefetch_related_objects(instances, model, lookups, using)` from
`zeeb_orm.query.prefetch` — the same machinery, without a queryset. See
[prefetch_related_objects()](../orm/queries.md#prefetch_related_objects).

---

## Distinct

### distinct()

Return distinct results (row-level de-duplication). Field arguments are
not supported and raise `NotSupportedError` — de-duplicate on specific
columns with `values()`/`values_list()` + `distinct()` instead.

```python
# All unique rows
users = await User.objects.distinct().all()

# Unique values of one column
emails = await User.objects.values_list("email", flat=True).distinct()
```

`Meta.ordering` applies to a distinct query only when every column it names is
selected (a `DISTINCT` query may only sort by selected columns, and adding the
column would change what is de-duplicated); otherwise the query is unordered.
An explicit `order_by()` is compiled as written. `first()`/`last()` then fall
back to the primary key if it is selected, else raise `TypeError`.

---

## Update Methods

### update(\*\*kwargs)

Bulk update matching records.

```python
# Update all
count = await User.objects.all().update(is_active=True)

# Update filtered
count = await User.objects.filter(is_banned=True).update(is_active=False)

# With F expressions
count = await Product.objects.all().update(price=F("price") * 1.1)

# A ForeignKey by name (instance or primary key) or as <name>_id
count = await Post.objects.filter(author=None).update(author=alice)
count = await Post.objects.filter(pk=post_id).update(author_id=alice.pk)
```

Keys must be local fields of the model; an unknown name or a many-to-many
field raises `FieldError`.

### bulk_update(objects, fields)

Update multiple objects efficiently.

```python
users = await User.objects.all()
for user in users:
    user.login_count += 1

await User.objects.bulk_update(users, ["login_count"])

# ForeignKeys are written from their id — "author" and "author_id" both work
await Post.objects.bulk_update(posts, ["author", "status"], batch_size=500)
```

Each batch is a single `UPDATE ... SET col = CASE WHEN pk = ... THEN ... END
WHERE pk IN (...)`; `batch_size` caps the objects per statement (by default
enough to stay under ~900 bind parameters). Returns the number of rows
matched. Primary-key and many-to-many fields are rejected, and no signals are
sent.

---

## Delete Methods

### delete()

Delete matching records.

```python
# Delete all (careful!)
count = await User.objects.delete()

# Delete filtered
count = await User.objects.filter(is_banned=True).delete()
```

---

## Creation Methods

### create(\*\*kwargs)

Create and return new object.

```python
user = await User.objects.create(
    name="John",
    email="john@example.com"
)
```

### bulk_create(objects, batch_size=None, ignore_conflicts=False)

Create multiple objects efficiently.

```python
users = await User.objects.bulk_create([
    User(name="John", email="john@example.com"),
    User(name="Jane", email="jane@example.com"),
])

# At most 500 rows per INSERT statement
await User.objects.bulk_create(many_users, batch_size=500)
```

Each batch is one multi-row INSERT (objects whose set of non-NULL columns
differs go in separate statements, so column defaults still apply). The
objects get their primary keys: client-generated keys (the default UUID
primary key) are set before the insert; database-generated keys are read back
with `RETURNING` — batched on PostgreSQL, one row per statement on SQLite and
MySQL, where returned rows cannot be matched to their parameters.

`ignore_conflicts=True` skips rows that violate a unique constraint instead of
aborting the whole insert:

```python
users = await User.objects.bulk_create(new_users, ignore_conflicts=True)
```

Two things to know before relying on it:

- It is **dialect-gated** — PostgreSQL, SQLite and MySQL only. Anything else
  raises `NotSupportedError`.
- A conflicting object is **still in the returned list**, unsaved
  (`obj._state.persisted` is `False`), and its primary key may be `None`.
  The return value is not a list of what was persisted. Re-query if you need
  the rows that actually landed. With client-generated keys the conflict
  check is batched on PostgreSQL and SQLite (`RETURNING` reports the inserted
  keys); otherwise those rows are inserted one per statement.

`bulk_create()` does not fire `pre_save` / `post_save` signals — it is a single
bulk INSERT, not a loop over `save()`.

### get_or_create(\*\*kwargs, defaults=None)

Get existing or create new.

```python
user, created = await User.objects.get_or_create(
    email="john@example.com",
    defaults={"name": "John"}
)
# created is True if new object was created
```

The create uses the plain keyword arguments plus `defaults` (lookups such as
`email__iexact` select but are not assigned; callable values are called). It
runs in its own `atomic()` block — a savepoint inside an enclosing
transaction (on SQLite it joins the enclosing transaction directly: SQLite
aborts only the failing statement, and a first-statement savepoint would
commit on release) — and if it fails with `IntegrityError` because a
concurrent caller created the row first, the lookup is repeated and that row
is returned with `created=False`.

### update_or_create(\*\*kwargs, defaults=None, create_defaults=None)

Update existing or create new.

```python
user, created = await User.objects.update_or_create(
    email="john@example.com",
    defaults={"name": "John Doe", "is_active": True}
)

# Different values when the row is created
user, created = await User.objects.update_or_create(
    email="john@example.com",
    defaults={"last_seen": now},
    create_defaults={"last_seen": now, "name": "John"},
)
```

Runs in one transaction (joining an enclosing `atomic()` on the same
database): the lookup takes a row lock
(`SELECT ... FOR UPDATE`, except on SQLite), the create is race-safe as in
`get_or_create()`, and the update saves only the `defaults` fields (plus
`auto_now` fields) via `save(update_fields=...)`.

---

## Raw Queries

### raw(sql, params)

Execute raw SQL.

```python
# Named parameters
users = await User.objects.raw(
    "SELECT * FROM users WHERE created_at > :date",
    {"date": "2024-01-01"}
)

# Positional parameters
users = await User.objects.raw("SELECT * FROM users WHERE age > ? AND role = ?", [18, "admin"])
```

Values are always bound, never spliced into the SQL. `?` (with a list) and
`:name` (with a dict) inside string literals, quoted identifiers and comments
are left alone — `WHERE note = 'why?'` has no placeholder. The number of `?`
placeholders must match the number of values (`ValueError` otherwise).

---

## QuerySet Methods Summary

| Category | Methods |
|----------|---------|
| **Filtering** | `filter()`, `exclude()`, `none()` |
| **Retrieval** | `all()`, `get()`, `first()`, `last()`, `exists()`, `count()` |
| **Ordering** | `order_by()` |
| **Slicing** | `[start:end]` |
| **Annotation** | `annotate()`, `aggregate()` |
| **Values** | `values()`, `values_list()` |
| **Field Selection** | `only()`, `defer()` |
| **Relations** | `select_related()`, `prefetch_related()` |
| **Distinct** | `distinct()` |
| **Update** | `update()`, `bulk_update()` |
| **Delete** | `delete()` |
| **Create** | `create()`, `bulk_create()`, `get_or_create()`, `update_or_create()` |
| **Raw** | `raw()` |

---

## QuerySet Chaining

QuerySets are lazy and chainable:

```python
# Build query
queryset = User.objects
queryset = queryset.filter(is_active=True)
queryset = queryset.exclude(is_banned=True)
queryset = queryset.order_by("-created_at")
queryset = queryset.limit(10)

# Execute when needed
users = await queryset.all()
```

## Next Steps

- [Expressions](expressions.md) - Expression reference
- [Field Types](field-types.md) - Field type reference
- [Queries](../orm/queries.md) - Query guide
