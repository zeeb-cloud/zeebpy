"""The SELECT a queryset builds: its FROM clause, its columns and what they cost.

A SELECT names its FROM clause itself instead of asking SQLAlchemy for it.

``Select.get_final_froms()`` answers "which tables would this read?" by building
a compiler and a compile state for the whole statement, outside SQLAlchemy's
compiled cache: on every query, at a cost that grows with the selected columns.
The queryset already knows the answer (its table, joined to what its
``JoinContext`` registered), so it states it.

* ``TestNoCompileOutsideTheCache`` counts compile states: a query whose
  statement is cached builds none.
* ``TestSqlIsUnchanged`` compares the SQL with the FROM clause SQLAlchemy would
  have derived, over generated combinations of the queryset's methods.
* ``TestSubqueriesKeepTheirTable``: ``Exists``/``Subquery`` replace the select
  list, which used to drop a FROM clause that only the select list implied.

The columns:

* ``TestSqlIsTheSameInEveryProcess``: no part of a statement follows the order
  of a ``set``, which changes with ``PYTHONHASHSEED``.
* ``TestExistsReadsNoColumns``: ``exists()`` selects ``1`` for the model's
  columns, except where they decide which rows there are, and answers what
  fetching a row did.
"""

import os
import random
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import event
from sqlalchemy.dialects import mysql, postgresql, sqlite
from sqlalchemy.sql.selectable import SelectState

from zeeb_orm import (
    Case,
    Count,
    Exists,
    F,
    Max,
    Model,
    OuterRef,
    Q,
    Rank,
    Subquery,
    Sum,
    Value,
    When,
    Window,
    fields,
)
from zeeb_orm.exceptions import FieldError
from zeeb_orm.query.queryset import QuerySet
from zeeb_orm.testing import temporary_database


class SfAuthor(Model):
    name = fields.CharField(max_length=50)
    age = fields.IntegerField(null=True)

    class Meta:
        table_name = "sf_authors"


class SfTag(Model):
    name = fields.CharField(max_length=50)

    class Meta:
        table_name = "sf_tags"


class SfPost(Model):
    title = fields.CharField(max_length=50)
    views = fields.IntegerField(default=0)
    author = fields.ForeignKey(SfAuthor, related_name="posts")
    editor = fields.ForeignKey(SfAuthor, related_name="edited", null=True)
    tags = fields.ManyToMany(SfTag, related_name="posts")

    class Meta:
        table_name = "sf_posts"
        ordering = ["title"]


MODELS = (SfAuthor, SfTag, SfPost)
DIALECTS = (sqlite.dialect(), postgresql.dialect(), mysql.dialect())


@pytest.fixture
async def world():
    async with temporary_database(*MODELS):
        ann = await SfAuthor.objects.create(name="Ann", age=30)
        await SfAuthor.objects.create(name="Bob")
        for index in range(3):
            await SfPost.objects.create(title=f"p{index}", views=index, author=ann)
        yield


@pytest.fixture
def compile_states(monkeypatch):
    """The statements a SELECT compile state is built for, in order."""
    built = []
    original = SelectState.__init__

    def record(self, statement, *args, **kwargs):
        built.append(statement)
        original(self, statement, *args, **kwargs)

    monkeypatch.setattr(SelectState, "__init__", record)
    return built


def posts_of_author():
    return SfPost.objects.filter(author_id=OuterRef("id"))


QUERIES = {
    "all": lambda: SfPost.objects.all(),
    "filter": lambda: SfPost.objects.filter(title="p1", views__gte=1),
    "exclude": lambda: SfPost.objects.exclude(title="p1"),
    "order and slice": lambda: SfPost.objects.order_by("-views")[1:2],
    "distinct": lambda: SfPost.objects.distinct(),
    "only": lambda: SfPost.objects.only("title"),
    "values": lambda: SfPost.objects.values("title"),
    "constant values": lambda: SfPost.objects.annotate(one=Value(1)).values("one"),
    "join filter": lambda: SfPost.objects.filter(author__name="Ann"),
    "select_related": lambda: SfPost.objects.select_related("author"),
    "prefetch_related": lambda: SfAuthor.objects.prefetch_related("posts"),
    "aggregation": lambda: SfPost.objects.values("author").annotate(n=Count("id")),
    "subquery": lambda: SfAuthor.objects.annotate(
        top=Subquery(posts_of_author().order_by("-views").values("title")[:1])
    ),
    "exists annotation": lambda: SfAuthor.objects.annotate(any=Exists(posts_of_author())),
    "first": lambda: SfPost.objects.filter(title="p1").first(),
    "get": lambda: SfPost.objects.get(title="p1"),
    "count": lambda: SfPost.objects.filter(title="p1").count(),
    "sliced count": lambda: SfPost.objects.filter(title="p1")[:2].count(),
    "exists": lambda: SfPost.objects.filter(title="p1").exists(),
    "aggregate": lambda: SfPost.objects.filter(views__gte=1).aggregate(total=Sum("views")),
}


class TestNoCompileOutsideTheCache:
    @pytest.mark.parametrize("query", QUERIES.values(), ids=QUERIES.keys())
    async def test_a_cached_query_builds_no_compile_state(self, world, compile_states, query):
        await query()
        assert compile_states, "the first run compiles, so the counter must see it"
        compile_states.clear()

        await query()
        assert compile_states == []

    @pytest.mark.parametrize("query", ["filter", "join filter", "subquery"])
    def test_building_a_statement_builds_no_compile_state(self, compile_states, query):
        QUERIES[query]()._build_select()
        assert compile_states == []


# Generated querysets


def _conditions(rng):
    """One random filter()/exclude() argument, some across relations."""
    return rng.choice(
        [
            lambda: Q(title="a"),
            lambda: Q(title__in=["a", "b"]),
            lambda: Q(title__icontains="a") | Q(views__lt=3),
            lambda: ~Q(views=1) & Q(editor__isnull=True),
            lambda: Q(views__gt=F("id")),
            lambda: Q(author__name="a"),
            lambda: Q(editor__age__gte=3) | Q(title="a"),
            lambda: Q(tags__name="a"),
            lambda: Q(author__posts__views__gt=3),
        ]
    )()


def _annotation(rng):
    """One random annotation: constant, per row, correlated or aggregate."""
    authors = SfAuthor.objects.filter(id=OuterRef("author_id"))
    return rng.choice(
        [
            lambda: Value(1),
            lambda: F("views") * 2,
            lambda: F("author__name"),
            lambda: Case(When(views__gt=3, then=Value("hot")), default=Value("cold")),
            lambda: Window(Rank(), order_by="-views"),
            lambda: Exists(authors.filter(age__gt=3)),
            lambda: Subquery(authors.values("name")),
            lambda: Subquery(authors.annotate(one=Value(1)).values("one")),
            lambda: Subquery(
                SfPost.objects.filter(author__name="a").values("title").order_by("-views")[:1]
            ),
            lambda: Count("*"),
            lambda: Count("tags"),
            lambda: Sum("views"),
        ]
    )()


def _random_queryset(rng):
    """A queryset from a random sequence of chained methods."""
    qs = SfPost.objects.all()
    aliases = []

    def annotate(qs):
        alias = f"x{len(aliases)}"
        aliases.append(alias)
        return qs.annotate(**{alias: _annotation(rng)})

    def values(qs):
        names = rng.sample(["id", "title", "author", "author__name", *aliases], rng.randint(1, 2))
        return rng.choice([qs.values, qs.values_list])(*names)

    steps = [
        lambda qs: qs.filter(_conditions(rng)),
        lambda qs: qs.exclude(_conditions(rng)),
        annotate,
        values,
        lambda qs: qs.filter(**{f"{rng.choice(aliases)}__isnull": False}) if aliases else qs,
        lambda qs: qs.order_by(
            *rng.sample(["-views", "title", "author__name", *aliases], rng.randint(0, 2))
        ),
        lambda qs: qs.distinct(),
        lambda qs: rng.choice([qs.only, qs.defer])("title", "views"),
        lambda qs: qs.select_related(rng.choice(["author", "editor"])),
    ]
    for step in rng.choices(steps, k=rng.randint(0, 6)):
        qs = step(qs)
    if rng.random() < 0.3:
        low = rng.randint(0, 3)
        qs = qs[low : low + rng.randint(1, 5)]
    return qs


def _outcome(seed, dialect):
    """The SQL and parameters of a seed's rows and count, or why it is refused."""
    qs = _random_queryset(random.Random(seed))
    try:
        statements = (qs._build_select(), qs._build_count_select())
    except FieldError as exc:  # e.g. filtering on a window annotation
        return exc
    compiled = [stmt.compile(dialect=dialect) for stmt in statements]
    return [(str(each), each.params) for each in compiled]


def _without_from(stmt):
    """``stmt`` with nothing stated, so its FROM clause follows from its columns."""
    derived = stmt._generate()
    derived._from_obj = ()
    return derived


class TestSqlIsUnchanged:
    #: Enough for every pair of steps to meet many times over.
    SEEDS = range(600)

    @pytest.mark.parametrize("dialect", DIALECTS, ids=lambda dialect: dialect.name)
    def test_the_stated_from_clause_is_the_derived_one(self, monkeypatch, dialect):
        """Also for the statements nested in annotations and in a count."""
        SfPost.tags.get_through_table()
        stated = {seed: _outcome(seed, dialect) for seed in self.SEEDS}
        refused = {seed for seed, outcome in stated.items() if isinstance(outcome, FieldError)}

        build = QuerySet._build_select_with_joins
        derived_froms = []

        def build_derived(self):
            stmt, joins = build(self)
            if joins.has_joins:
                return stmt, joins
            table = self.model._get_table()
            derived = _without_from(stmt)
            derived_froms.append(derived.get_final_froms())
            # Added only when nothing selected or filtered on reads the table.
            return derived if table in derived_froms[-1] else derived.select_from(table), joins

        monkeypatch.setattr(QuerySet, "_build_select_with_joins", build_derived)
        for seed in set(self.SEEDS) - refused:
            assert stated[seed] == _outcome(seed, dialect), f"seed {seed}"

        # The comparison is worth something only while the generator is.
        assert len(refused) < len(self.SEEDS) / 10
        assert len(derived_froms) > len(self.SEEDS) / 2, "too few querysets without a JOIN"
        assert [] in derived_froms, "no queryset without a column of its table"

    def test_a_query_that_reads_no_column_still_selects_from_its_table(self):
        qs = SfPost.objects.annotate(one=Value(1)).values("one").order_by()
        assert str(qs._build_select().compile(dialect=sqlite.dialect())).endswith("FROM sf_posts")


class TestSubqueriesKeepTheirTable:
    """The FROM clause survives ``Exists``/``Subquery`` replacing the columns."""

    async def test_exists_over_an_unfiltered_queryset_reads_the_table(self, world):
        has_tags = SfAuthor.objects.annotate(any=Exists(SfTag.objects.all())).values_list(
            "any", flat=True
        )
        assert [bool(value) for value in await has_tags] == [False, False]
        await SfTag.objects.create(name="python")
        assert [bool(value) for value in await has_tags.all()] == [True, True]

    async def test_exists_over_a_grouped_queryset_keeps_its_having(self, world):
        prolific = SfPost.objects.values("author").annotate(n=Count("id"))
        for minimum, expected in ((2, True), (3, False)):
            rows = await SfAuthor.objects.annotate(
                any=Exists(prolific.filter(n__gt=minimum))
            ).values_list("any", flat=True)
            assert [bool(value) for value in rows] == [expected, expected]

    async def test_subquery_over_a_row_count_reads_the_table(self, world):
        """``count(*)`` names no table; ``last`` does, but Subquery drops it."""
        counted = (
            SfPost.objects.annotate(n=Count("*")).values("n").annotate(last=Max("views")).order_by()
        )
        rows = await SfAuthor.objects.annotate(n=Subquery(counted)).values_list("n", flat=True)
        assert rows == [3, 3]


class TestSqlIsTheSameInEveryProcess:
    """One text per query: databases cache plans by it, and tests compare it."""

    def test_only_selects_in_the_order_of_the_model(self):
        qs = SfPost.objects.only("author", "views", "title").order_by()
        assert str(qs._build_select().compile(dialect=sqlite.dialect())).split() == (
            "SELECT sf_posts.id, sf_posts.title, sf_posts.views, sf_posts.author_id FROM sf_posts"
        ).split()

    def test_the_hash_seed_changes_no_statement(self):
        code = (
            "from tests import test_select_from_clause as module\n"
            "module.SfPost.tags.get_through_table()\n"
            "for seed in range(150):\n"
            "    print(seed, module._outcome(seed, module.DIALECTS[0]))\n"
        )
        outputs = [
            subprocess.run(
                [sys.executable, "-c", code],
                cwd=Path(__file__).resolve().parent.parent,
                env={**os.environ, "PYTHONHASHSEED": hash_seed},
                capture_output=True,
                text=True,
                timeout=120,
                check=True,
            ).stdout.splitlines()
            for hash_seed in ("0", "1", "2", "3")
        ]
        assert len(outputs[0]) >= 150
        for other in outputs[1:]:
            assert other == outputs[0]


@pytest.fixture
async def shelf():
    """Rows the generated conditions match some of."""
    async with temporary_database(*MODELS) as database:
        ann = await SfAuthor.objects.create(name="a", age=5)
        bob = await SfAuthor.objects.create(name="b")
        tag = await SfTag.objects.create(name="a")
        for title, views, author, editor in (
            ("a", 1, ann, None),
            ("a", 4, bob, ann),
            ("b", 5, ann, bob),
            ("c", 2, bob, None),
        ):
            post = await SfPost.objects.create(
                title=title, views=views, author=author, editor=editor
            )
            if views > 3:
                await post.tags.add(tag)
        yield database


@pytest.fixture
def executed(shelf):
    """The SQL sent to the database, in order."""
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(" ".join(statement.split()))

    engine = shelf.get_engine().sync_engine
    event.listen(engine, "before_cursor_execute", record)
    yield statements
    event.remove(engine, "before_cursor_execute", record)


async def _has_a_row(qs):
    """What ``exists()`` means: fetching one row of ``qs`` yields one."""
    clone = qs._clone()
    clone._set_limits(None, 1)
    return len(await clone._fetch_all()) > 0


POSTS_PER_AUTHOR = SfPost.objects.values("author").annotate(n=Count("id"))

#: Querysets whose existence is a matter of their WHERE clause and their JOINs.
WITHOUT_COLUMNS = {
    "filter": lambda: SfPost.objects.filter(title="a"),
    "none": lambda: SfPost.objects.none(),
    "slice": lambda: SfPost.objects.order_by("views")[1:3],
    "slice past the end": lambda: SfPost.objects.all()[4:],
    "empty slice": lambda: SfPost.objects.all()[2:2],
    "distinct": lambda: SfPost.objects.distinct(),
    "distinct slice": lambda: SfPost.objects.values("title").distinct()[:2],
    "values": lambda: SfPost.objects.values("title", "author__name"),
    "select_related": lambda: SfPost.objects.select_related("author", "editor"),
    "prefetch_related": lambda: SfAuthor.objects.prefetch_related("posts"),
    "join": lambda: SfPost.objects.filter(tags__name="a")[1:],
    "multiplied by a join": lambda: SfAuthor.objects.values("posts__title")[3:],
    "unselected annotation": lambda: (
        SfPost.objects.annotate(twice=F("views") * 2).filter(twice=8).values("id")
    ),
}

#: Querysets that select annotations, which stay: the first one has a row even
#: over no rows, like the aggregate it wraps.
WITH_ANNOTATIONS = {
    "window over an aggregate": lambda: (
        SfPost.objects.filter(title="z")
        .annotate(total=Window(Sum(Count("id"))))
        .values("total")
        .order_by()
    ),
    "ordered": lambda: SfPost.objects.annotate(twice=F("views") * 2).order_by("-twice"),
    "filtered": lambda: SfPost.objects.annotate(twice=F("views") * 2).filter(twice=8),
    "filtered subquery": lambda: SfAuthor.objects.annotate(
        any=Exists(posts_of_author().filter(views__gt=4))
    ).filter(any=True),
    "window": lambda: SfPost.objects.annotate(rank=Window(Rank(), order_by="-views")),
}

#: Querysets whose columns decide which rows there are.
WITH_COLUMNS = {
    "distinct from an offset": lambda: SfPost.objects.values("title").distinct()[3:],
    "grouped": lambda: POSTS_PER_AUTHOR.all(),
    "grouped past the end": lambda: POSTS_PER_AUTHOR.order_by("n")[2:],
    "having": lambda: POSTS_PER_AUTHOR.filter(n__gt=2),
    "having per object": lambda: SfAuthor.objects.annotate(n=Count("posts")).filter(n=2),
    "one group of no rows": lambda: (
        SfPost.objects.filter(title="z").annotate(one=Value(1)).values("one").annotate(n=Count("*"))
    ),
    "union": lambda: SfPost.objects.filter(title="z").union(SfPost.objects.filter(title="a")),
    "intersection": lambda: SfPost.objects.filter(title="b").intersection(
        SfPost.objects.filter(title="a")
    ),
}


class TestExistsReadsNoColumns:
    @pytest.mark.parametrize("query", WITHOUT_COLUMNS.values(), ids=WITHOUT_COLUMNS.keys())
    async def test_it_selects_one(self, executed, query):
        expected = await _has_a_row(query())
        executed.clear()

        assert await query().exists() is expected
        assert len(executed) == 1, "and prefetches nothing"
        assert executed[0].startswith("SELECT 1 FROM ")
        assert "ORDER BY" not in executed[0]

    @pytest.mark.parametrize("query", WITH_ANNOTATIONS.values(), ids=WITH_ANNOTATIONS.keys())
    async def test_it_keeps_only_the_selected_annotations(self, executed, query):
        expected = await _has_a_row(query())
        aliases = query()._selected_annotation_aliases()

        assert await query().exists() is expected
        selected = query()._build_exists_select().selected_columns.keys()
        assert selected[1:] == aliases
        assert executed[-1].startswith("SELECT 1, ")

    async def test_an_annotation_named_like_a_column_is_the_one_kept(self, executed):
        assert await SfPost.objects.annotate(title=F("views") * 2).exists() is True
        assert executed == [
            "SELECT 1, sf_posts.views * ? AS title FROM sf_posts LIMIT ? OFFSET ?"
        ]

    async def test_dropping_distinct_adds_no_join(self, executed, monkeypatch):
        """``distinct()`` ignores a default ordering it does not select."""
        monkeypatch.setattr(SfPost._meta, "ordering", ["author__name"])
        assert await SfPost.objects.values("title").distinct().exists() is True
        assert executed == ["SELECT 1 FROM sf_posts LIMIT ? OFFSET ?"]

    async def test_an_evaluated_queryset_sends_nothing(self, executed):
        qs = SfPost.objects.filter(title="a")
        await qs
        executed.clear()
        assert await qs.exists() is True
        assert executed == []

    async def test_a_raw_queryset_runs_its_own_sql(self, shelf):
        by_title = "SELECT * FROM sf_posts WHERE title = :title"
        assert await SfPost.objects.raw(by_title, {"title": "a"}).exists() is True
        assert await SfPost.objects.raw(by_title, {"title": "z"}).exists() is False

    @pytest.mark.parametrize("query", WITH_COLUMNS.values(), ids=WITH_COLUMNS.keys())
    async def test_it_keeps_columns_that_decide_the_rows(self, executed, query):
        expected = await _has_a_row(query())
        fetched = executed[-1]

        assert await query().exists() is expected
        assert executed[-1] == fetched

    async def test_a_row_lock_is_still_taken_on_the_rows(self, monkeypatch):
        """``select_for_update().exists()`` locks the row it finds."""
        ran = []

        async def fetch(self):
            ran.append((self._for_update is not None, self._limit))
            return [object()]

        monkeypatch.setattr(QuerySet, "_fetch_all", fetch)
        assert await SfPost.objects.select_for_update().exists() is True
        assert ran == [(True, 1)]

    async def test_it_answers_what_fetching_a_row_did(self, shelf):
        answers = {True: 0, False: 0}
        for seed in range(400):
            qs = _random_queryset(random.Random(seed))
            try:
                expected = await _has_a_row(qs)
            except FieldError:
                continue
            assert await qs.exists() is expected, f"seed {seed}"
            answers[expected] += 1
        assert min(answers.values()) > 40, answers
