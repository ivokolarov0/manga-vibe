"""Database tables (SPEC section 5). All fields exist now; later phases fill them."""

from collections.abc import Callable, Iterable
from datetime import datetime
from typing import Any, NoReturn

from sqlalchemy import (
    JSON,
    Boolean,
    ColumnElement,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    cast,
    select,
    text,
)
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, object_session, relationship, validates

from app.times import now


def lower_names(people: Iterable[dict] | None) -> list[dict]:
    """Series.authors as it's kept: every name in lower case, the rest as given (also an entry that isn't
    {name, role}, a plugin's mistake)."""
    return [
        {**p, "name": p["name"].lower()} if isinstance(p, dict) and isinstance(p.get("name"), str) else p
        for p in people or []
    ]


class Base(DeclarativeBase):
    pass


class Shelf(Base):
    """What the app calls a *library* (Manga, Comics...): a set of series shown together, with its own
    reader default and an optional password. Called a shelf in the code, because `Library` below is
    a scanned library folder (the name it has had since the start). Series are on their folder's
    shelf unless the owner put them on another one (`Series.shelf_id`). See app/shelves.py."""

    __tablename__ = "shelf"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String)
    # reading mode (paged or vertical) for its series (see app/direction.py); None: Settings → Reader
    reader_mode: Mapped[str | None] = mapped_column(String)
    # "scrypt$n$r$p$salt$hash" (app/shelves.py), never the password itself; None: not locked
    password_hash: Mapped[str | None] = mapped_column(String)
    # goes up whenever the password changes, so browsers unlocked with the old one are locked again
    lock_version: Mapped[int] = mapped_column(Integer, default=0)
    # the folder this shelf was made for by the app (named like it); removing that folder removes the
    # shelf too while it's empty. None once the owner renames or sets it up, or if they made it.
    made_for_folder: Mapped[int | None] = mapped_column(Integer)
    # how it looks (#608, builtin/libraries/look.py). The picture on its card on Home: None (a random cover),
    # "series" (picture_series_id's cover) or "own" (picture_version, app/library_pictures.py)
    picture: Mapped[str | None] = mapped_column(String)
    picture_series_id: Mapped[int | None] = mapped_column(ForeignKey("series.id", ondelete="SET NULL"))
    picture_version: Mapped[str | None] = mapped_column(String)
    color: Mapped[str | None] = mapped_column(String)  # "#rrggbb"; None: by its place in the list
    icon: Mapped[str | None] = mapped_column(String)  # one of look.ICONS; None: a coloured dot
    # the metadata sources (provider plugin ids) its series are searched in; None: all of them, []: none
    metadata_sources: Mapped[list | None] = mapped_column(JSON)
    # the order they're tried in (#650), with the ones that aren't used now in their places; None: the general
    # order (the metadata_order setting)
    metadata_order: Mapped[list | None] = mapped_column(JSON)
    # the plugins (ids) that leave its series alone (#649); None: every plugin is on, also ones installed later
    plugins_off: Mapped[list | None] = mapped_column(JSON)
    # with a password (#636): where its series stay out of even while it's unlocked, of "continue", "home" (and All),
    # "stats" and "plugins" (the installed ones). None: never picked, so nowhere. No effect without a password
    hidden_from: Mapped[list | None] = mapped_column(JSON)
    # how long the password opens it for, in minutes; 0: until Lock now, None: 12 hours
    unlock_minutes: Mapped[int | None] = mapped_column(Integer)
    # how its series' pages show their books (setting_rules.BOOK_VIEWS), for who picked no view for the series;
    # None: each person's series_book_view setting
    book_view: Mapped[str | None] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Library(Base):
    """A library folder (LIBRARY_PATHS, or added in Settings): what the scanner reads. Its series show
    on its shelf (the app's "library", see Shelf)."""

    __tablename__ = "library"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String)
    root_path: Mapped[str] = mapped_column(String, unique=True)
    # the library its series show in, unless a series picks another one
    shelf_id: Mapped[int | None] = mapped_column(ForeignKey("shelf.id", ondelete="SET NULL"))
    # no longer used: the reading mode moved to the shelf (copied there and cleared by
    # shelves.shelf_for_folder() after migration 14)
    reader_mode: Mapped[str | None] = mapped_column(String)
    # the same folder outside Docker (e.g. /volume1/manga or \\NAS\manga), typed by the owner:
    # the app only sees root_path, the mount inside the container
    host_path: Mapped[str | None] = mapped_column(String)
    # each book file directly in the folder is a series of its own (#628), next to the folders
    root_files: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Series(Base):
    __tablename__ = "series"
    id: Mapped[int] = mapped_column(primary_key=True)
    library_id: Mapped[int] = mapped_column(ForeignKey("library.id", ondelete="CASCADE"), index=True)  # its folder
    # the library (shelf) the owner moved it to; None: its folder's. Never changed by a scan.
    shelf_id: Mapped[int | None] = mapped_column(ForeignKey("shelf.id", ondelete="SET NULL"), index=True)
    # its folder, right inside the library folder; or its one book file there (Library.root_files), and
    # folder_name is then the file's name without the extension
    folder_path: Mapped[str] = mapped_column(String, unique=True)
    folder_name: Mapped[str] = mapped_column(String)
    sort_title: Mapped[str] = mapped_column(String, index=True)

    # metadata (phase 2)
    title_english: Mapped[str | None] = mapped_column(String)
    title_romaji: Mapped[str | None] = mapped_column(String)
    title_native: Mapped[str | None] = mapped_column(String)
    synonyms: Mapped[list] = mapped_column(JSON, default=list)
    description: Mapped[str | None] = mapped_column(Text)
    publication_status: Mapped[str] = mapped_column(String, default="UNKNOWN")
    start_year: Mapped[int | None] = mapped_column(Integer)
    format: Mapped[str | None] = mapped_column(String)
    country_of_origin: Mapped[str | None] = mapped_column(String)
    chapters_total: Mapped[int | None] = mapped_column(Integer)
    volumes_total: Mapped[int | None] = mapped_column(Integer)
    average_score: Mapped[int | None] = mapped_column(Integer)
    authors: Mapped[list] = mapped_column(JSON, default=list)
    # its ids on other sites are SeriesExternalId rows (series.ids, below)
    poster_path: Mapped[str | None] = mapped_column(String)
    poster_source: Mapped[str] = mapped_column(String, default="first_page")
    match_status: Mapped[str] = mapped_column(String, default="unmatched")
    match_confidence: Mapped[int | None] = mapped_column(Integer)
    matched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    locked_fields: Mapped[list] = mapped_column(JSON, default=list)
    match_candidates: Mapped[list | None] = mapped_column(JSON)  # top results when not auto-accepted
    metadata_source: Mapped[dict | None] = mapped_column(JSON)  # {"provider": "anilist", "id": "123"}
    banner_url: Mapped[str | None] = mapped_column(String)

    reader_mode: Mapped[str | None] = mapped_column(String)  # per-series reading mode (paged or vertical)
    # the owner says the collection is complete whatever the numbers say (e.g. omnibus editions);
    # not metadata, so a refresh never changes it
    collection_complete: Mapped[bool] = mapped_column(Boolean, default=False)
    # the editions MangaUpdates lists (app/metadata/editions.py): [{"volumes": 18, "names": ["Kanzenban"]}]
    editions: Mapped[list | None] = mapped_column(JSON(none_as_null=True))
    # the owner's pick of edition (its volume count); None: worked out from the pages per file
    edition_volumes: Mapped[int | None] = mapped_column(Integer)
    has_duplicates: Mapped[bool] = mapped_column(Boolean, default=False)
    # the shelf's spines show each volume's cover ("volume", the default when None) or the series'
    # poster ("series"), e.g. when the files start with credits pages (#337); a book can say otherwise
    spine_from: Mapped[str | None] = mapped_column(String)
    # …and the books' fronts the same, a choice of its own (#351): each volume's cover or the poster
    cover_from: Mapped[str | None] = mapped_column(String)
    # its content rating (#404, app/metadata/rating.py): safe | suggestive | mature, None unrated. What the
    # metadata says, and the owner's own (Edit), which wins
    content_rating: Mapped[str | None] = mapped_column(String, index=True)
    content_rating_manual: Mapped[str | None] = mapped_column(String)
    # which chapters make up each volume, for chapter files without a volume number (app/volume_lists.py):
    # the owner's own split [[first, last], ...] in volume order, and MangaDex's list
    # {"source": "mangadex", "id", "at", "volumes": [[volume, [chapters]], ...]}, asked in the background
    volume_split: Mapped[list | None] = mapped_column(JSON(none_as_null=True))
    volume_list: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))
    added_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    # when a scan last found a new book in it after it was added (not the books it came with, nor books
    # going missing or being read again): Home's Recently updated and the library's "updated" sort. Indexed:
    # the newest 10 without sorting every series (#533)
    books_added_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    missing_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # what the books' numbers say (app/api/common.py numbering()), stored whenever they change;
    # None until worked out
    numbering: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))

    books: Mapped[list["Book"]] = relationship(back_populates="series", cascade="all, delete-orphan")
    external_ids: Mapped[list["SeriesExternalId"]] = relationship(cascade="all, delete-orphan", passive_deletes=True)
    meta_rows: Mapped[list["SeriesMeta"]] = relationship(cascade="all, delete-orphan", passive_deletes=True)
    source_rows: Mapped[list["SeriesSource"]] = relationship(cascade="all, delete-orphan", passive_deletes=True)

    @validates("authors")
    def _lower_authors(self, _key: str, people: list[dict] | None) -> list[dict]:
        return lower_names(people)  # sites write them differently: one spelling, whoever sets them

    # --- what only one site has (series_meta, #332): {"mangabaka": {"content_rating": "safe"}, ...}
    @property
    def meta(self) -> dict:
        out = {}
        for x in self.meta_rows:
            out.setdefault(x.source, {})[x.key] = x.value
        return out

    def meta_value(self, key: str, source: str | None = None) -> Any:
        """The value one source gave under `key`, or None. Without `source`: the metadata source's, else
        (a locked one kept from an earlier match) the first source's by name."""
        rows = sorted(
            (x for x in self.meta_rows if x.key == key and source in (None, x.source)),
            key=lambda x: (x.source != (self.metadata_source or {}).get("provider"), x.source),
        )
        return rows[0].value if rows else None

    # --- its ids on other sites (series_external_id, #332): {"anilist": "30013", "mangabaka": "123", ...}
    @property
    def ids(self) -> dict:
        return {x.site: x.value for x in self.external_ids}

    def external_id(self, site: str) -> str | None:
        """Its id on `site` ("anilist", "mal", "mangaupdates", "mangadex", "mangabaka"...), a string, or None."""
        return next((x.value for x in self.external_ids if x.site == site), None)

    def set_external_id(self, site: str, value: object) -> None:
        """Set (or with None or "", remove) its id on `site`."""
        value = None if value is None else str(value).strip()
        row = next((x for x in self.external_ids if x.site == site), None)
        if not value:
            if row is not None:
                self.external_ids.remove(row)
        elif row is None:
            self.external_ids.append(SeriesExternalId(site=site, value=value))
        else:
            row.value = value

    @classmethod
    def has_external_id(cls, site: str, values: Iterable[object] | None = None) -> ColumnElement[bool]:
        """In SQL: it has an id on `site`, or one of `values` (compared as strings), e.g.
        db.query(Series).filter(Series.has_external_id("anilist", [30013, 30002]))."""
        q = select(SeriesExternalId.series_id).where(SeriesExternalId.site == site)
        if values is not None:
            q = q.where(SeriesExternalId.value.in_([str(v) for v in values]))
        return cls.id.in_(q)

    # --- the current user's own (SeriesState, app/users.py): read and set like columns. In SQL, join
    # SeriesState for the user instead (filters.my_state()).
    def state(self, create: bool = False) -> "SeriesState | None":
        """The current user's SeriesState row for this series, or None (made when create=True).
        Kept on the object per user, so a list asks the database once (filters.load_states())."""
        from app import users

        uid = users.current_id()
        cache = vars(self).setdefault("_mv_states", {})
        if uid in cache and (cache[uid] is not None or not create):
            return cache[uid]
        db = object_session(self)
        st = db.get(SeriesState, (uid, self.id)) if db is not None and self.id is not None else None
        if st is None and create and db is not None:  # a series in no session has no row to make
            st = SeriesState(user_id=uid, series_id=self.id, favorite=False)
            db.add(st)
        cache[uid] = st
        return st

    # (staticmethods only while the class body runs: they make the properties below, then go)
    @staticmethod
    def _get(name: str, empty: object = None) -> Callable[["Series"], Any]:
        return lambda self: getattr(self.state(), name) if self.state() is not None else empty

    @staticmethod
    def _set(name: str) -> Callable[["Series", Any], None]:
        def setter(self: "Series", value: Any) -> None:  # quoted: Series isn't made yet (3.12 reads it now)
            st = self.state(create=value not in (None, False))  # clearing needs no row (bulk unread)
            if st is not None:
                setattr(st, name, value)

        return setter

    reading_status = property(_get("reading_status"), _set("reading_status"))  # set by hand; None: from progress
    favorite = property(_get("favorite", False), _set("favorite"))
    last_read_at = property(_get("last_read_at"), _set("last_read_at"))  # for Continue reading
    book_view = property(_get("book_view"), _set("book_view"))  # grid | list | shelf; None: the setting
    del _get, _set

    # The four ids that were columns until Plugin API 42, for plugins written before: read and set like
    # then, and in queries' filters and columns (Series.mal_id.is_not(None)). Not in a bulk
    # query.update(): with the name as a string that says what to use instead (with Series.mal_id as the
    # key, SQLAlchemy's own error, as the label hides the name). New code uses ids and external_id().
    @staticmethod
    def _old_id(site: str, as_int: bool) -> hybrid_property[Any]:
        def get(self: "Series") -> int | str | None:
            v = self.external_id(site)
            if as_int:
                return int(v) if v and v.isdigit() else None  # a number, as the column was
            return v

        def put(self: "Series", value: object) -> None:
            self.set_external_id(site, value)

        def expr(cls: "type[Series]") -> ColumnElement[Any]:
            q = (
                select(SeriesExternalId.value)
                .where(SeriesExternalId.series_id == cls.id, SeriesExternalId.site == site)
                .scalar_subquery()
            )
            return (cast(q, Integer) if as_int else q).label(f"{site}_id")

        def update(cls: "type[Series]", value: object) -> NoReturn:
            raise NotImplementedError(
                f"Series.{site}_id is no column since Plugin API 42: set "
                f"series.set_external_id({site!r}, value) on each series instead"
            )

        return hybrid_property(get, put, expr=expr).update_expression(update)

    anilist_id = _old_id("anilist", True)
    mal_id = _old_id("mal", True)
    mangaupdates_id = _old_id("mangaupdates", False)
    mangadex_id = _old_id("mangadex", False)
    del _old_id


class SeriesExternalId(Base):
    """A series' id on another site (#332), the ones metadata providers give: "anilist", "mal",
    "mangaupdates", "mangadex", "mangabaka"... Any site, no column per site. Kept until the series is
    unmatched; a refresh adds and changes ids but doesn't drop the ones it doesn't give."""

    __tablename__ = "series_external_id"
    __table_args__ = (Index("ix_series_external_id_site_value", "site", "value"),)
    series_id: Mapped[int] = mapped_column(ForeignKey("series.id", ondelete="CASCADE"), primary_key=True)
    site: Mapped[str] = mapped_column(String, primary_key=True)
    value: Mapped[str] = mapped_column(String)


class SeriesMeta(Base):
    """A field only one site has (#332, step 2), from a provider's "extra": MangaBaka's content rating...
    One row per series, source (the provider's id) and key; the value is any JSON value. It belongs to the
    source: a refresh replaces that source's rows, unmatching removes them (except locked ones, "extra" or
    "extra:<key>" in locked_fields). Fine to keep and show; for filtering or sorting a column on series."""

    __tablename__ = "series_meta"
    series_id: Mapped[int] = mapped_column(ForeignKey("series.id", ondelete="CASCADE"), primary_key=True)
    source: Mapped[str] = mapped_column(String, primary_key=True)
    key: Mapped[str] = mapped_column(String, primary_key=True)
    value: Mapped[object] = mapped_column(JSON)


class SeriesSource(Base):
    """Another metadata source of a series, next to the one it's matched with (Series.metadata_source): what it adds
    is put together with that one's (app/metadata/combine.py). One row per series and source (the provider's id)."""

    __tablename__ = "series_source"
    series_id: Mapped[int] = mapped_column(ForeignKey("series.id", ondelete="CASCADE"), primary_key=True)
    source: Mapped[str] = mapped_column(String, primary_key=True)
    # its entry there; None: the owner took this source away, so it isn't looked up for the series again
    item_id: Mapped[str | None] = mapped_column(String)
    # what its fetch() gave last, for when it can't be reached: a refresh then keeps what it added
    data: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))


class SeriesState(Base):
    """One user's own about a series (app/users.py): reading status set by hand, favorite, last read.
    The owner's (user 1) came from the series table (migration 15)."""

    __tablename__ = "series_state"
    __table_args__ = (Index("ix_series_state_read", "user_id", "last_read_at"),)
    user_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    series_id: Mapped[int] = mapped_column(ForeignKey("series.id", ondelete="CASCADE"), primary_key=True, index=True)
    reading_status: Mapped[str | None] = mapped_column(String)
    favorite: Mapped[bool] = mapped_column(Boolean, default=False)
    last_read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # how the series page shows its books for this person: grid, list, shelf or pages; None: its library's
    # (Shelf.book_view), else their series_book_view setting
    book_view: Mapped[str | None] = mapped_column(String)


# Covering index for what the library grid, reading status and collection checks read about many
# books at once: SQLite answers those from the index alone, without loading the (wide) book rows.
BOOK_NUMBERS_COLUMNS = (
    "series_id",
    "missing_since",
    "hidden",
    "extra",
    "override_extra",
    "override_volume",
    "volume",
    "override_chapter",
    "chapter",
    "override_chapter_end",
    "chapter_end",
    "page_count",
    "format",
)


class Book(Base):
    __tablename__ = "book"
    __table_args__ = (
        Index("ix_book_numbers", *BOOK_NUMBERS_COLUMNS),
        # Needs attention looks for the few broken and duplicate files; these skip all the others.
        # Written "IS 1" because that's what SQLAlchemy sends for .is_(True): "= 1" wouldn't be used.
        Index("ix_book_error", "series_id", sqlite_where=text("error IS NOT NULL")),
        Index("ix_book_duplicate", "series_id", sqlite_where=text("duplicate_flag IS 1")),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    series_id: Mapped[int] = mapped_column(ForeignKey("series.id", ondelete="CASCADE"), index=True)
    path: Mapped[str] = mapped_column(String, unique=True)
    file_name: Mapped[str] = mapped_column(String)
    file_size: Mapped[int] = mapped_column(Integer, default=0)
    mtime: Mapped[float] = mapped_column(Float, default=0)
    format: Mapped[str] = mapped_column(String)  # zip, rar, 7z, folder, epub, pdf
    page_count: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(String)  # unreadable/corrupt file message

    volume: Mapped[float | None] = mapped_column(Float)
    chapter: Mapped[float | None] = mapped_column(Float)
    chapter_end: Mapped[float | None] = mapped_column(Float)
    extra: Mapped[bool] = mapped_column(Boolean, default=False)
    extra_index: Mapped[float | None] = mapped_column(Float)
    revision: Mapped[int] = mapped_column(Integer, default=1)

    override_volume: Mapped[float | None] = mapped_column(Float)
    override_chapter: Mapped[float | None] = mapped_column(Float)
    override_chapter_end: Mapped[float | None] = mapped_column(Float)  # "chapters 10-18" in one file
    override_extra: Mapped[bool | None] = mapped_column(Boolean)
    # placed by hand (#530): the id of the book it was put right behind, 0 for the start (walker.apply_order)
    sort_override: Mapped[int | None] = mapped_column(Integer)
    hidden_by_owner: Mapped[bool] = mapped_column(Boolean, default=False)

    hidden: Mapped[bool] = mapped_column(Boolean, default=False)  # older revision or owner-hidden
    duplicate_flag: Mapped[bool] = mapped_column(Boolean, default=False)
    sort_index: Mapped[int] = mapped_column(Integer, default=0)
    thumbnail_path: Mapped[str | None] = mapped_column(String)
    missing_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # its spine on the shelf (#337): "volume" or "series" cover against the series' choice (None: the
    # series'), and its own uploaded picture {"ratio": width / height, "v": version} (app/spines.py)
    spine_from: Mapped[str | None] = mapped_column(String)
    spine_picture: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))
    # its front on the shelf (#351, step 3), the same apart from the spine: which cover, its own picture
    cover_from: Mapped[str | None] = mapped_column(String)
    cover_picture: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))

    series: Mapped[Series] = relationship(back_populates="books")

    # what ordering and labels use: the owner's manual values win over the parsed file name
    @property
    def eff_volume(self) -> float | None:
        return self.override_volume if self.override_volume is not None else self.volume

    @property
    def eff_chapter(self) -> float | None:
        return self.override_chapter if self.override_chapter is not None else self.chapter

    @property
    def eff_chapter_end(self) -> float | None:
        return self.override_chapter_end if self.override_chapter is not None else self.chapter_end

    @property
    def eff_extra(self) -> bool:
        return self.override_extra if self.override_extra is not None else self.extra

    @property
    def has_override(self) -> bool:
        return (
            any(v is not None for v in (self.override_volume, self.override_chapter, self.override_extra))
            or self.hidden_by_owner
        )

    # every user's progress in it (one row each, app/users.py); deleted with the book
    progress: Mapped[list["Progress"]] = relationship(back_populates="book", cascade="all, delete-orphan")


class Tag(Base):
    __tablename__ = "tag"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String, unique=True)  # in lower case, whoever sets it
    kind: Mapped[str] = mapped_column(String, default="tag")  # genre, tag, custom

    @validates("name")
    def _lower_name(self, _key: str, name: str) -> str:
        return name.lower()


class SeriesTag(Base):
    __tablename__ = "series_tag"
    series_id: Mapped[int] = mapped_column(ForeignKey("series.id", ondelete="CASCADE"), primary_key=True)
    tag_id: Mapped[int] = mapped_column(ForeignKey("tag.id", ondelete="CASCADE"), primary_key=True)
    rank: Mapped[int | None] = mapped_column(Integer)
    is_spoiler: Mapped[bool] = mapped_column(Boolean, default=False)


class Link(Base):
    __tablename__ = "link"
    id: Mapped[int] = mapped_column(primary_key=True)
    series_id: Mapped[int] = mapped_column(ForeignKey("series.id", ondelete="CASCADE"), index=True)
    site: Mapped[str] = mapped_column(String)
    url: Mapped[str] = mapped_column(String)


class Progress(Base):
    __tablename__ = "progress"
    # one row per user and book (app/users.py); covering: the per-series counts read only these columns
    __table_args__ = (
        Index("ix_progress_user_book", "user_id", "book_id", unique=True),
        Index("ix_progress_user_state", "user_id", "book_id", "completed", "page"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, default=1)
    book_id: Mapped[int] = mapped_column(ForeignKey("book.id", ondelete="CASCADE"), index=True)
    page: Mapped[int] = mapped_column(Integer, default=0)
    completed: Mapped[bool] = mapped_column(Boolean, default=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, index=True)
    # the reader that saved it last (a random id per browser tab or app, #430); None for a Read / Unread button
    device: Mapped[str | None] = mapped_column(String, nullable=True)
    book: Mapped[Book] = relationship(back_populates="progress")


class Bookmark(Base):
    """A page someone marked in a book, with an optional note (#400). One per user, book and page; goes
    with the book. page_count: the book's pages when it was made, so a book whose file changed to another
    number of pages can say the page may have moved."""

    __tablename__ = "bookmark"
    __table_args__ = (Index("ix_bookmark_user_book_page", "user_id", "book_id", "page", unique=True),)
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, default=1)
    book_id: Mapped[int] = mapped_column(ForeignKey("book.id", ondelete="CASCADE"), index=True)
    page: Mapped[int] = mapped_column(Integer)
    note: Mapped[str] = mapped_column(String, default="")
    page_count: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Notification(Base):
    """One notification in one person's inbox (#513; app/notifications.py sends them). Sent to everyone or the
    admins, it's one row per account, so each reads and deletes their own. `title` and `body` are English
    texts with {name} placeholders, `values` what goes in them: shown in the reader's language. `plural`: the
    title's plural form, picked by values["n"]. `plugin`: who sent it ("" for the app); `key`: sending again
    with the same plugin and key replaces it (unread again) instead of adding another."""

    __tablename__ = "notification"
    __table_args__ = (
        Index("ix_notification_user_read", "user_id", "read_at"),
        # one per person, sender and key (send() upserts on it); rows without a key never clash (NULLs differ)
        Index("ux_notification_user_key", "user_id", "plugin", "key", unique=True),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer)
    category: Mapped[str] = mapped_column(String)
    title: Mapped[str] = mapped_column(String)
    plural: Mapped[str | None] = mapped_column(String, nullable=True)
    body: Mapped[str] = mapped_column(String, default="")
    values: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    link: Mapped[str] = mapped_column(String, default="")
    plugin: Mapped[str] = mapped_column(String, default="")
    key: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, index=True)
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SeriesTotal(Base):
    """How many visible books a series has (total) and how many of them aren't extras (main). Kept by
    SQLite triggers on book (app/db.py READING_COUNT_TRIGGERS), never written by the app: lists read
    these instead of counting every book of every series."""

    __tablename__ = "series_total"
    series_id: Mapped[int] = mapped_column(ForeignKey("series.id", ondelete="CASCADE"), primary_key=True)
    total: Mapped[int] = mapped_column(Integer, default=0)
    main: Mapped[int] = mapped_column(Integer, default=0)


class SeriesRead(Base):
    """One user's reading of a series' visible books: read (done), started but not read (started), and
    read among the ones that aren't extras (done_main). Kept by SQLite triggers on progress and book,
    like SeriesTotal; the reading status, unread count and their filters and sorts come from these."""

    __tablename__ = "series_read"
    user_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    series_id: Mapped[int] = mapped_column(ForeignKey("series.id", ondelete="CASCADE"), primary_key=True, index=True)
    done: Mapped[int] = mapped_column(Integer, default=0)
    started: Mapped[int] = mapped_column(Integer, default=0)
    done_main: Mapped[int] = mapped_column(Integer, default=0)


class Setting(Base):
    __tablename__ = "setting"
    key: Mapped[str] = mapped_column(String, primary_key=True)
    value: Mapped[dict | list | str | int | float | bool | None] = mapped_column(JSON)


class PluginPage(Base):
    """Per-page values written by plugins (e.g. the translated text of one page).
    Deleted with the book, and when the book's file changes."""

    __tablename__ = "plugin_page"
    __table_args__ = (UniqueConstraint("plugin", "book_id", "page"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    plugin: Mapped[str] = mapped_column(String)
    book_id: Mapped[int] = mapped_column(ForeignKey("book.id", ondelete="CASCADE"), index=True)
    page: Mapped[int] = mapped_column(Integer)
    value: Mapped[dict | list | str | int | float | bool | None] = mapped_column(JSON)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class PluginSeriesData(Base):
    """Per-series values a plugin keeps for itself (e.g. a translator's notes on the characters).
    Unlike PluginField, never shown in the app. Deleted with the series."""

    __tablename__ = "plugin_series"
    __table_args__ = (UniqueConstraint("plugin", "series_id", "key"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    plugin: Mapped[str] = mapped_column(String)
    series_id: Mapped[int] = mapped_column(ForeignKey("series.id", ondelete="CASCADE"), index=True)
    key: Mapped[str] = mapped_column(String)
    value: Mapped[dict | list | str | int | float | bool | None] = mapped_column(JSON)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class OverlayHidden(Base):
    """An overlay box the owner hid in the reader (e.g. a wrong translation over the art).
    `box` is the box's position on the page ("x,y"), so it survives the plugin redoing the page."""

    __tablename__ = "overlay_hidden"
    __table_args__ = (UniqueConstraint("book_id", "plugin", "page", "box"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    book_id: Mapped[int] = mapped_column(ForeignKey("book.id", ondelete="CASCADE"), index=True)
    plugin: Mapped[str] = mapped_column(String)
    page: Mapped[int] = mapped_column(Integer)
    box: Mapped[str] = mapped_column(String)


class PluginField(Base):
    """Extra per-series values written by plugins (e.g. 'translation group')."""

    __tablename__ = "plugin_field"
    __table_args__ = (UniqueConstraint("series_id", "plugin", "key"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    series_id: Mapped[int] = mapped_column(ForeignKey("series.id", ondelete="CASCADE"), index=True)
    plugin: Mapped[str] = mapped_column(String)
    key: Mapped[str] = mapped_column(String)
    label: Mapped[str] = mapped_column(String)
    value: Mapped[dict | list | str | int | float | bool | None] = mapped_column(JSON)
