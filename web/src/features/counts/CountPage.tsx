import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link, useParams } from "react-router-dom";
import { useAuth } from "../../app/auth";
import { apiErrorText } from "../../lib/errors";
import { usePendingEntries } from "../../lib/usePending";
import { useScansRefused } from "../../lib/useScansRefused";
import { OneCountTab } from "../goods-in/OneTab";
import { LineStateBadge } from "../goods-in/ReceiptBadge";
import { useWords } from "../goods-in/words";
import { COUNTS } from "../stock/StockPage";
import { CountBadge, useScopeText } from "./CountBadge";
import { useCount } from "./countData";
import { Counting } from "./Counting";
import { CountReviewPage } from "./CountReviewPage";
import { EntryList, EntryProblem } from "./EntryList";
import { PostedCount, PostingCount } from "./PostedCount";
import { Reopen } from "./steps";
import { COUNT, POST, type Count } from "./types";

/** Entries that had not arrived when the counting ended: they are not in the count. */
function LeftOver({ id, reopen }: { id: string; reopen: boolean }) {
  const { t } = useTranslation();
  const words = useWords();
  const { lines } = usePendingEntries(id);
  if (lines.length === 0) return null;
  return (
    <section aria-label={t("counts.leftTitle")} className="banner banner--warning">
      <h2>{t("counts.leftTitle")}</h2>
      <p>{t(reopen ? "counts.leftReview" : "counts.leftOver")}</p>
      <ul className="left-over">
        {lines.map((l) => (
          <li key={l.id}>
            <strong dir="auto">{words.name(l.product)}</strong> · {words.amount(l.values.quantity, l.product.unit_type)} · {t(`counts.areas.${l.values.area}`)}{" "}
            <LineStateBadge state={l.state} />{" "}
            {l.problem && <EntryProblem countId={id} entry={l} />}
          </li>
        ))}
      </ul>
    </section>
  );
}

/** Being reviewed, or done with, for someone who may not see the differences. */
function OnlyEntries({ count }: { count: Count }) {
  const { t } = useTranslation();
  const { can } = useAuth();
  const scanned = useScansRefused();
  const review = count.status === "review";
  return (
    <>
      {scanned && <p role="status" className="banner banner--warning">{t("counts.scanned")}</p>}
      {review && (
        <div className="banner">
          <p>{t("counts.inReview")}</p>
          {can(COUNT) && <Reopen id={count.id} />}
        </div>
      )}
      {count.status === "posting" && <p role="status" className="banner">{t("counts.beingPosted")}</p>}
      <EntryList countId={count.id} live={review} />
    </>
  );
}

/** One stock count, as far as it is and as far as this user may see it. */
export function CountPage() {
  const { t } = useTranslation();
  const { can } = useAuth();
  const id = useParams().id!;
  const words = useWords();
  const scopeText = useScopeText();
  const query = useCount(id);
  const count = query.data;
  const title = useRef<HTMLHeadingElement>(null);
  /** What was typed or scanned here and not saved, when someone ended the counting. */
  const unfinished = useRef("");
  const [dropped, setDropped] = useState("");
  /** What the reviewer sent back to be counted again, until the counting ends. */
  const [sentBack, setSentBack] = useState("");
  const status = count?.status;
  const { queue } = usePendingEntries(id);
  useEffect(() => {
    if (status !== undefined && status !== "open" && status !== "review") queue.dropChecks(); // too late to ask
  }, [queue, status]);
  const before = useRef(status);
  // Another step, taken here or by a colleague: the buttons are other ones, the heading says so.
  useEffect(() => {
    if (before.current !== undefined && before.current !== status) {
      title.current?.focus();
      setDropped(before.current === "open" ? unfinished.current : "");
      if (before.current === "open") setSentBack("");
    }
    before.current = status;
  }, [status]);
  const back = <p><Link to={COUNTS} className="row-link">{t("counts.back")}</Link></p>;

  if (!count) {
    return (
      <section>
        {back}
        {query.isError ? <p role="alert" className="form-error">{apiErrorText(query.error)}</p> : <p role="status" className="center-note">{t("app.loading")}</p>}
        {query.isError && <p><button type="button" className="btn" onClick={() => void query.refetch()}>{t("orders.tryAgain")}</button></p>}
        <LeftOver id={id} reopen={false} />
      </section>
    );
  }
  const open = count.status === "open";
  const counting = open && can(COUNT);
  return (
    <section key={id}>
      {back}
      <h1 ref={title} tabIndex={-1}>
        {t("counts.one")} <bdi dir="ltr" className="whole">{count.number}</bdi> <CountBadge status={count.status} />
      </h1>
      <p className="receive__order"><strong>{scopeText(count)}</strong></p>
      {open && sentBack && <p role="status" className="banner banner--done">{sentBack}</p>}
      {dropped && <p role="alert" className="banner banner--warning">{t("counts.leftUnfinished", { what: dropped })}</p>}
      {!counting && <LeftOver id={id} reopen={count.status === "review" && can(COUNT)} />}
      {counting ? <OneCountTab id={id}><Counting count={count} stale={query.isRefetchError} onUnfinished={(what) => void (unfinished.current = what)} /></OneCountTab>
        : open || !can(POST) ? (count.status === "cancelled" ? <EntryList countId={id} live={false} /> : <OnlyEntries count={count} />)
        : count.status === "review" ? <CountReviewPage count={count} onSentBack={setSentBack} />
        : count.status === "posting" ? <PostingCount count={count} />
        : count.status === "posted" ? <PostedCount count={count} />
        : <EntryList countId={id} live={false} />}
      <dl className="facts">
        <div><dt>{t("goodsIn.started")}</dt><dd>{words.by(count.created_by_name, count.created_at)}</dd></div>
        {count.posted_at && <div><dt>{t("counts.postedBy")}</dt><dd>{words.by(count.posted_by_name, count.posted_at)}</dd></div>}
      </dl>
    </section>
  );
}
