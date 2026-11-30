/* Legal records have user-defined structured payloads; field schemas below validate their shape. */
/* eslint-disable @typescript-eslint/no-explicit-any */
import { useEffect, useState, useCallback } from "react";
import { useSearchParams, Link } from "react-router-dom";
import { request } from "@/lib/api";
import { useAuth } from "@/contexts/AuthContext";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { Badge } from "@/components/ui/badge";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { useToast } from "@/hooks/use-toast";
import Icon from "@/components/ui/icon";
import LoanNbkiOperation from "./loans/LoanNbkiOperation";
import {
  stages,
  kinds,
  states,
  recordFields,
  bankruptcyFields,
  documentFields,
  Field,
} from "./collections/forms";

type Row = Record<string, any>;
const today = () => {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
};
const rub = (v: any) =>
  new Intl.NumberFormat("ru-RU", {
    style: "currency",
    currency: "RUB",
    maximumFractionDigits: 2,
  }).format(Number(v || 0));
const dt = (v: any) =>
  v ? String(v).slice(0, 10).split("-").reverse().join(".") : "—";
const selectClass =
  "flex h-10 w-full rounded-md border border-input bg-background px-3 py-2 text-sm";
const get = <T,>(
  action: string,
  params: Record<string, string | number> = {},
) => request<T>("GET", { entity: "collections", action, ...params });
const post = (body: Row) =>
  request<Row>("POST", { entity: "collections" }, body);
const statusText = (s: string) =>
  ({
    new: "В очереди",
    ready: "Готово",
    exported: "Отправлено",
    accepted: "Принято",
    rejected: "Отклонено",
    needs_data: "Нужны сведения",
    excluded: "Исключено",
  })[s] || s;

function FormFields({
  fields,
  value,
  set,
  detail,
}: {
  fields: Field[];
  value: Row;
  set: (v: Row) => void;
  detail?: Row;
}) {
  const change = (key: string, v: any) => set({ ...value, [key]: v });
  return (
    <div className="grid gap-4 md:grid-cols-2">
      {fields.map((f) => {
        const v = value[f.key];
        let options = f.options;
        if (f.type === "document")
          options = Object.fromEntries(
            (detail?.documents || []).map((d: Row) => [
              d.id,
              `№${d.id} · ${d.name}`,
            ]),
          );
        if (f.type === "record")
          options = Object.fromEntries(
            (detail?.records || []).map((r: Row) => [
              r.id,
              `${kinds[r.kind]} · ${r.title}`,
            ]),
          );
        if (f.type === "collateral")
          options = Object.fromEntries(
            (detail?.collateral || []).map((r: Row) => [
              r.id,
              `№${r.id} · ${r.collateral_type} · ${r.description || r.address || ""}`,
            ]),
          );
        if (f.type === "checkbox")
          return (
            <label
              key={f.key}
              className="flex items-start gap-2 text-sm py-2 md:col-span-2"
            >
              <input
                type="checkbox"
                className="mt-1"
                checked={v === true}
                onChange={(e) => change(f.key, e.target.checked)}
              />
              {f.label}
            </label>
          );
        if (f.type === "payments")
          return (
            <fieldset
              key={f.key}
              className="md:col-span-2 rounded-md border p-3"
            >
              <legend className="text-sm px-1">{f.label}</legend>
              <div className="max-h-40 overflow-auto space-y-2">
                {(detail?.payments || []).map((p: Row) => (
                  <label key={p.id} className="flex gap-2 text-sm">
                    <input
                      type="checkbox"
                      checked={(v || []).includes(p.id)}
                      onChange={(e) =>
                        change(
                          f.key,
                          e.target.checked
                            ? [...(v || []), p.id]
                            : (v || []).filter((id: number) => id !== p.id),
                        )
                      }
                    />
                    {dt(p.payment_date)} · {rub(p.amount)} · №{p.id}
                  </label>
                ))}
              </div>
            </fieldset>
          );
        if (f.type === "schedule")
          return (
            <fieldset
              key={f.key}
              className="md:col-span-2 rounded-md border p-3 space-y-2"
            >
              <legend className="text-sm px-1">{f.label}</legend>
              {(v || []).map((r: Row, i: number) => (
                <div key={i} className="flex gap-2">
                  <Input
                    aria-label="Дата платежа"
                    type="date"
                    value={r.date}
                    onChange={(e) =>
                      change(
                        f.key,
                        v.map((x: Row, j: number) =>
                          i === j ? { ...x, date: e.target.value } : x,
                        ),
                      )
                    }
                  />
                  <Input
                    aria-label="Сумма платежа"
                    type="number"
                    min="0.01"
                    step="0.01"
                    value={r.amount}
                    onChange={(e) =>
                      change(
                        f.key,
                        v.map((x: Row, j: number) =>
                          i === j ? { ...x, amount: e.target.value } : x,
                        ),
                      )
                    }
                  />
                  <Button
                    type="button"
                    variant="ghost"
                    aria-label="Удалить строку"
                    onClick={() =>
                      change(
                        f.key,
                        v.filter((_: Row, j: number) => i !== j),
                      )
                    }
                  >
                    ×
                  </Button>
                </div>
              ))}
              <Button
                type="button"
                size="sm"
                variant="outline"
                onClick={() =>
                  change(f.key, [...(v || []), { date: "", amount: "" }])
                }
              >
                Добавить платеж
              </Button>
            </fieldset>
          );
        return (
          <div
            key={f.key}
            className={
              f.type === "textarea"
                ? "md:col-span-2 space-y-1.5"
                : "space-y-1.5"
            }
          >
            <Label htmlFor={"collection-" + f.key}>{f.label}</Label>
            {f.type === "boolean" ? (
              <select
                id={"collection-" + f.key}
                className={selectClass}
                value={v === true ? "yes" : v === false ? "no" : ""}
                onChange={(e) =>
                  change(
                    f.key,
                    e.target.value === "" ? null : e.target.value === "yes",
                  )
                }
              >
                <option value="">Не подтверждено</option>
                <option value="yes">Да</option>
                <option value="no">Нет</option>
              </select>
            ) : options ? (
              <select
                id={"collection-" + f.key}
                className={selectClass}
                value={v ?? ""}
                onChange={(e) => change(f.key, e.target.value)}
              >
                <option value="">Выберите…</option>
                {Object.entries(options).map(([k, t]) => (
                  <option key={k} value={k}>
                    {t}
                  </option>
                ))}
              </select>
            ) : f.type === "textarea" ? (
              <Textarea
                id={"collection-" + f.key}
                rows={3}
                value={v ?? ""}
                onChange={(e) => change(f.key, e.target.value)}
              />
            ) : (
              <Input
                id={"collection-" + f.key}
                type={f.type || "text"}
                step={f.type === "number" ? "0.01" : undefined}
                min={f.type === "number" ? "0" : undefined}
                value={v ?? ""}
                onChange={(e) => change(f.key, e.target.value)}
              />
            )}
          </div>
        );
      })}
    </div>
  );
}

export default function Collections() {
  const { user, isAdmin } = useAuth();
  const { toast } = useToast();
  const [params, setParams] = useSearchParams();
  const [workspace, setWorkspace] = useState<Row>({
    cases: [],
    tasks: [],
    organizations: [],
    users: [],
    access: [],
  });
  const [detail, setDetail] = useState<Row | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [search, setSearch] = useState("");
  const [org, setOrg] = useState("");
  const [view, setView] = useState("today");
  const [tab, setTab] = useState("overview");
  const [modal, setModal] = useState("");
  const [form, setForm] = useState<Row>({});
  const [busy, setBusy] = useState(false);
  const [upload, setUpload] = useState<File | null>(null);
  const caseId = params.get("case");
  const loanId = params.get("loan");
  const canEdit = user?.role === "admin" || user?.role === "lawyer";
  const refresh = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const w = await get<Row>("list", loanId ? { loan_id: loanId } : {});
      setWorkspace(w);
      if (caseId) setDetail(await get<Row>("detail", { case_id: caseId }));
      else setDetail(null);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  }, [caseId, loanId]);
  useEffect(() => {
    refresh();
  }, [refresh]);
  const act = async (body: Row) => {
    setBusy(true);
    try {
      await post({ ...body, case_id: detail?.id });
      setModal("");
      await refresh();
      toast({ title: "Сохранено" });
    } catch (e) {
      toast({ title: (e as Error).message, variant: "destructive" });
    } finally {
      setBusy(false);
    }
  };
  const openCase = async (r: Row) => {
    if (r.id) {
      setParams({ case: String(r.id) });
      return;
    }
    setBusy(true);
    try {
      const c = await post({ action: "create", loan_id: r.loan_id });
      setParams({ case: String(c.id) });
    } catch (e) {
      toast({ title: (e as Error).message, variant: "destructive" });
    } finally {
      setBusy(false);
    }
  };
  const download = async (id: number) => {
    setBusy(true);
    try {
      const file = await get<Row>("download", {
        case_id: detail!.id,
        document_id: id,
      });
      const raw = Uint8Array.from(atob(file.content_base64), (c) =>
        c.charCodeAt(0),
      );
      const url = URL.createObjectURL(new Blob([raw], { type: file.mime }));
      const a = document.createElement("a");
      a.href = url;
      a.download = file.name;
      a.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (e) {
      toast({ title: (e as Error).message, variant: "destructive" });
    } finally {
      setBusy(false);
    }
  };
  const beginRecord = (kind: string, r?: Row) => {
    setForm(
      r
        ? { ...r, data: { ...r.data } }
        : {
            kind,
            title: "",
            status: Object.keys(states[kind])[0],
            occurred_on: today(),
            due_on: "",
            amount: "",
            data: {},
          },
    );
    setModal("record");
  };
  const beginDoc = () => {
    setForm({
      template: "bankruptcy_claim",
      format: "docx",
      representative: user?.name || "",
      calculation_date: today(),
      principal: detail?.loan.balance,
      interest: "",
      penalty: "",
      costs: "0",
      recipient: detail?.bankruptcy?.data.court_name || "",
    });
    setModal("generate");
  };
  const save = async () => {
    if (modal === "upload") {
      if (!upload) {
        toast({ title: "Выберите файл", variant: "destructive" });
        return;
      }
      if (upload.size > 10 * 1024 * 1024) {
        toast({ title: "Файл не более 10 МБ", variant: "destructive" });
        return;
      }
      const raw = await upload.arrayBuffer();
      let binary = "";
      for (const b of new Uint8Array(raw)) binary += String.fromCharCode(b);
      await act({
        action: "upload",
        ...form,
        name: upload.name,
        content_base64: btoa(binary),
      });
      return;
    }
    if (modal === "bankruptcy")
      await act({
        action: "bankruptcy",
        data: form,
        version: detail?.bankruptcy?.version || 0,
      });
    else if (modal === "bki") await act({ action: "court_bki", ...form });
    else if (modal === "access") await act({ action: "access", ...form });
    else await act({ action: modal, ...form });
  };
  const filtered = workspace.cases.filter(
    (r: Row) =>
      (!org || String(r.org_id) === org) &&
      (!search ||
        `${r.member_name} ${r.contract_no}`
          .toLowerCase()
          .includes(search.toLowerCase())) &&
      (!loanId || String(r.loan_id) === loanId) &&
      (view === "court"
        ? r.stage === "court"
        : view === "execution"
          ? ["execution", "execution_ready", "repeat"].includes(r.stage)
          : view === "bankruptcy"
            ? !!r.bankruptcy_data
            : view === "settlement"
              ? r.stage === "settlement"
              : true),
  );
  const tasks = workspace.tasks.filter((t: Row) =>
    filtered.some((r: Row) => r.id === t.case_id),
  );
  const late = tasks.filter((t: Row) => t.due_on < today()).length;
  const recordKinds =
    tab === "court"
      ? ["court"]
      : tab === "execution"
        ? ["execution"]
        : tab === "bankruptcy"
          ? ["claim"]
          : tab === "settlement"
            ? ["settlement"]
            : tab === "finance"
              ? ["promise", "expense", "writeoff"]
              : ["action"];
  const inputFields: Field[] =
    modal === "update"
      ? [
          { key: "stage", label: "Стадия взыскания", options: stages },
          {
            key: "priority",
            label: "Приоритет",
            options: { normal: "Обычный", high: "Высокий", urgent: "Срочный" },
          },
          {
            key: "owner_id",
            label: "Ответственный",
            options: Object.fromEntries(
              workspace.users.map((u: Row) => [u.id, u.name]),
            ),
          },
          { key: "next_action", label: "Следующее действие" },
          { key: "next_date", label: "Срок следующего действия", type: "date" },
          {
            key: "close_basis",
            label: "Основание завершения",
            type: "textarea",
          },
        ]
      : modal === "generate"
        ? documentFields
        : modal === "bankruptcy"
          ? bankruptcyFields
          : modal === "task"
            ? [
                { key: "title", label: "Что сделать" },
                { key: "due_on", label: "Срок", type: "date" },
              ]
            : modal === "upload"
              ? [
                  { key: "document_type", label: "Вид документа" },
                  {
                    key: "document_date",
                    label: "Дата документа",
                    type: "date",
                  },
                  { key: "received_on", label: "Дата получения", type: "date" },
                  {
                    key: "original_location",
                    label: "Место хранения оригинала",
                  },
                  {
                    key: "record_id",
                    label: "Связанная запись",
                    type: "record",
                  },
                ]
              : modal === "bki"
                ? [
                    {
                      key: "occurred_at",
                      label: "Фактическое время события с часовым поясом",
                      hint: "Например 2026-11-30T14:30:00+03:00",
                    },
                    {
                      key: "known_on",
                      label: "Дата получения информации организацией",
                      type: "date",
                    },
                    {
                      key: "correct_unsent",
                      label:
                        "Исправить существующее неотправленное событие на этот же момент",
                      type: "checkbox",
                    },
                    {
                      key: "confirmed",
                      label:
                        "Показатели и момент события проверены по документу",
                      type: "checkbox",
                    },
                  ]
                : [];
  return (
    <div className="space-y-6 p-4 md:p-6 max-w-[1600px] mx-auto">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <div className="flex items-center gap-2">
            <Icon name="Scale" size={24} />
            <h1 className="text-2xl font-semibold">
              {detail ? "Дело взыскания" : "Взыскание"}
            </h1>
          </div>
          <p className="text-sm text-muted-foreground mt-1">
            {detail
              ? `${detail.member.name} · ${detail.loan.contract_no}`
              : "Сроки, судебная работа и исполнение обязательств"}
          </p>
        </div>
        <div className="flex gap-2">
          {detail ? (
            <Button variant="outline" onClick={() => setParams({})}>
              Все дела
            </Button>
          ) : isAdmin ? (
            <Button
              variant="outline"
              onClick={() => {
                setForm({ user_id: "", org_ids: [] });
                setModal("access");
              }}
            >
              Доступ юриста
            </Button>
          ) : null}
          <Button variant="outline" disabled={loading} onClick={refresh}>
            <Icon name="RefreshCw" size={16} />
          </Button>
        </div>
      </div>
      {error && (
        <div
          role="alert"
          className="border border-destructive/40 text-destructive rounded-lg p-4"
        >
          {error}
          <Button variant="link" onClick={refresh}>
            Повторить
          </Button>
        </div>
      )}
      {loading && !detail ? (
        <div className="py-16 text-center text-muted-foreground">
          Загрузка рабочего места…
        </div>
      ) : detail ? (
        <>
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4 border rounded-lg bg-card p-4">
            <div>
              <p className="text-xs text-muted-foreground">Организация</p>
              <p className="font-medium mt-1">{detail.organization.name}</p>
            </div>
            <div>
              <p className="text-xs text-muted-foreground">Основной долг CRM</p>
              <p className="font-semibold text-xl mt-1">
                {rub(detail.loan.balance)}
              </p>
            </div>
            <div>
              <p className="text-xs text-muted-foreground">
                Просрочка по графику
              </p>
              <p className="font-semibold mt-1">
                {rub(detail.overdue.overdue_amount)} ·{" "}
                {detail.overdue.overdue_days} дн.
              </p>
            </div>
            <div>
              <Badge
                variant={detail.stage === "closed" ? "secondary" : "default"}
              >
                {stages[detail.stage]}
              </Badge>
              <p className="text-sm mt-2">
                {detail.next_action || "Следующее действие не назначено"} ·{" "}
                {dt(detail.next_date)}
              </p>
              {canEdit && (
                <Button
                  size="sm"
                  variant="link"
                  className="px-0"
                  onClick={() => {
                    setForm({
                      version: detail.version,
                      stage: detail.stage,
                      priority: detail.priority,
                      owner_id: detail.owner_id,
                      next_action: detail.next_action,
                      next_date: detail.next_date,
                      close_basis: detail.close_basis,
                    });
                    setModal("update");
                  }}
                >
                  Изменить стадию / ответственного
                </Button>
              )}
            </div>
          </div>
          {detail.bankruptcy && (
            <div className="border-l-4 border-amber-500 bg-amber-50/50 dark:bg-amber-950/20 p-3 text-sm">
              Банкротство:{" "}
              {bankruptcyFields[0].options?.[detail.bankruptcy.data.procedure]}{" "}
              · {detail.bankruptcy.data.case_number}. Решение:{" "}
              {dt(detail.bankruptcy.data.decision_date)}. Состояние
              обязательства проверяется отдельно.
            </div>
          )}
          <nav
            className="flex gap-1 overflow-x-auto border-b pb-2"
            aria-label="Разделы дела"
          >
            {Object.entries({
              overview: "Обзор",
              actions: "Действия",
              court: "Суд",
              execution: "Исполнение",
              bankruptcy: "Банкротство",
              settlement: "Соглашения",
              finance: "Расчеты",
              documents: "Документы",
              bki: "БКИ",
              audit: "История",
            }).map(([key, label]) => (
              <Button
                key={key}
                variant={tab === key ? "default" : "ghost"}
                size="sm"
                onClick={() => setTab(key)}
              >
                {label}
              </Button>
            ))}
          </nav>
          {tab === "overview" ? (
            <div className="grid gap-6 lg:grid-cols-[1.5fr_1fr]">
              <section className="space-y-3">
                <div className="flex justify-between items-center">
                  <h2 className="font-semibold">Задачи по делу</h2>
                  {canEdit && (
                    <Button
                      size="sm"
                      onClick={() => {
                        setForm({ title: "", due_on: today() });
                        setModal("task");
                      }}
                    >
                      Добавить задачу
                    </Button>
                  )}
                </div>
                {detail.tasks.length === 0 ? (
                  <p className="text-muted-foreground text-sm py-6">
                    Нет задач. Назначьте следующий шаг.
                  </p>
                ) : (
                  detail.tasks.map((t: Row) => (
                    <div
                      key={t.id}
                      className="flex items-start gap-3 border-b py-3"
                    >
                      <input
                        aria-label={"Выполнено: " + t.title}
                        type="checkbox"
                        disabled={!canEdit || busy}
                        checked={t.done}
                        onChange={(e) =>
                          act({
                            action: "task",
                            id: t.id,
                            done: e.target.checked,
                          })
                        }
                      />
                      <div className="flex-1">
                        <p
                          className={
                            t.done ? "line-through text-muted-foreground" : ""
                          }
                        >
                          {t.title}
                        </p>
                        <p
                          className={
                            "text-xs mt-1 " +
                            (!t.done && t.due_on < today()
                              ? "text-destructive"
                              : "text-muted-foreground")
                          }
                        >
                          {dt(t.due_on)}
                        </p>
                      </div>
                    </div>
                  ))
                )}
              </section>
              <section className="space-y-4">
                <h2 className="font-semibold">Данные договора</h2>
                <p className="text-sm">
                  Выдан {dt(detail.loan.start_date)} · {rub(detail.loan.amount)}
                  <br />
                  Окончание {dt(detail.loan.end_date)}
                  <br />
                  Платежей: {detail.payments.length} · Обеспечений:{" "}
                  {detail.collateral.length}
                </p>
                {detail.collateral.map((c: Row) => (
                  <div key={c.id} className="border rounded p-3 text-sm">
                    {c.collateral_type} ·{" "}
                    {c.description || c.address || `№${c.id}`}
                  </div>
                ))}
                <div className="flex flex-wrap gap-2">
                  {canEdit && (
                    <>
                      <Button
                        variant="outline"
                        onClick={() => beginRecord("action")}
                      >
                        Записать действие
                      </Button>
                      <Button
                        variant="outline"
                        onClick={() => beginRecord("promise")}
                      >
                        Обещание оплаты
                      </Button>
                      <Button variant="outline" onClick={beginDoc}>
                        Сформировать документ
                      </Button>
                    </>
                  )}
                </div>
              </section>
            </div>
          ) : null}
          {tab === "bankruptcy" && (
            <section className="space-y-4">
              <div className="flex justify-between items-center">
                <h2 className="font-semibold">
                  Общее дело о банкротстве пайщика
                </h2>
                {canEdit && (
                  <Button
                    size="sm"
                    variant="outline"
                    onClick={() => {
                      setForm({ ...detail.bankruptcy?.data });
                      setModal("bankruptcy");
                    }}
                  >
                    {detail.bankruptcy
                      ? "Изменить сведения"
                      : "Добавить банкротство"}
                  </Button>
                )}
              </div>
              {detail.bankruptcy ? (
                <>
                  <div className="grid gap-3 md:grid-cols-3">
                    {bankruptcyFields
                      .filter(
                        (f) =>
                          detail.bankruptcy.data[f.key] &&
                          f.type !== "checkbox",
                      )
                      .map((f) => (
                        <div key={f.key} className="text-sm">
                          <div className="text-muted-foreground text-xs">
                            {f.label}
                          </div>
                          <p className="whitespace-pre-wrap break-words mt-1">
                            {f.type === "date"
                              ? dt(detail.bankruptcy.data[f.key])
                              : f.options?.[detail.bankruptcy.data[f.key]] ||
                                String(detail.bankruptcy.data[f.key])}
                          </p>
                        </div>
                      ))}
                  </div>
                  <div className="rounded-lg border p-4">
                    <p className="font-medium">
                      Срок предъявления:{" "}
                      {dt(
                        detail.bankruptcy.deadline.confirmed
                          ? detail.bankruptcy.deadline.confirmed_date
                          : detail.bankruptcy.deadline.date,
                      )}{" "}
                      ·{" "}
                      {detail.bankruptcy.deadline.confirmed
                        ? "Подтвержден юристом"
                        : "Требуется проверка"}
                    </p>
                    <p className="text-sm text-muted-foreground mt-1">
                      {detail.bankruptcy.deadline.basis}
                    </p>
                  </div>
                </>
              ) : (
                <p className="text-sm text-muted-foreground">
                  Зарегистрируйте процедуру, решение и публикации. Признание
                  банкротом не закрывает договор.
                </p>
              )}
              {canEdit && (
                <Button onClick={beginDoc}>
                  Сформировать требование кредитора
                </Button>
              )}
            </section>
          )}
          {[
            "actions",
            "court",
            "execution",
            "bankruptcy",
            "settlement",
            "finance",
          ].includes(tab) && (
            <section className="space-y-4">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h2 className="font-semibold">
                  {tab === "bankruptcy"
                    ? "Требования нашей организации"
                    : "Записи и документы-основания"}
                </h2>
                {canEdit && (
                  <div className="flex flex-wrap gap-2">
                    {recordKinds.map((k) => (
                      <Button
                        size="sm"
                        variant="outline"
                        key={k}
                        onClick={() => beginRecord(k)}
                      >
                        + {kinds[k]}
                      </Button>
                    ))}
                  </div>
                )}
              </div>
              {tab === "settlement" && (
                <p className="text-sm text-muted-foreground">
                  Соглашение сохраняет собственный график и историю. Изменения
                  договорных начислений проводятся отдельной подтвержденной
                  учетной операцией.
                </p>
              )}
              {tab === "finance" && (
                <div className="rounded border p-3 text-sm">
                  Остаток основного долга: {rub(detail.loan.balance)}. Решение о
                  списании фиксирует правовое основание и ссылку на учетную
                  операцию; само по себе оно не изменяет остатки.
                </div>
              )}
              {detail.records
                .filter((r: Row) => recordKinds.includes(r.kind))
                .map((r: Row) => (
                  <article
                    key={r.id}
                    className="border rounded-lg p-4 space-y-3"
                  >
                    <div className="flex items-start justify-between gap-3">
                      <div>
                        <p className="font-medium">{r.title}</p>
                        <p className="text-xs text-muted-foreground mt-1">
                          {kinds[r.kind]} · {dt(r.occurred_on)} ·{" "}
                          {states[r.kind][r.status]}
                        </p>
                      </div>
                      {canEdit && (
                        <Button
                          size="sm"
                          variant="outline"
                          onClick={() => beginRecord(r.kind, r)}
                        >
                          Изменить
                        </Button>
                      )}
                    </div>
                    {r.amount != null && (
                      <p className="font-medium">{rub(r.amount)}</p>
                    )}
                    <div className="grid gap-3 sm:grid-cols-2">
                      {recordFields[r.kind]
                        .filter(
                          (f) =>
                            r.data[f.key] !== undefined &&
                            r.data[f.key] !== "" &&
                            r.data[f.key] !== null &&
                            !["payments", "schedule"].includes(f.type || ""),
                        )
                        .map((f) => (
                          <div
                            className={
                              f.type === "textarea" ? "sm:col-span-2" : ""
                            }
                            key={f.key}
                          >
                            <p className="text-xs text-muted-foreground">
                              {f.label}
                            </p>
                            <p className="text-sm whitespace-pre-wrap break-words">
                              {typeof r.data[f.key] === "boolean"
                                ? r.data[f.key]
                                  ? "Да"
                                  : "Нет"
                                : f.options?.[r.data[f.key]] ||
                                  String(r.data[f.key])}
                            </p>
                          </div>
                        ))}
                    </div>
                    {r.kind === "promise" && (
                      <p
                        className={
                          r.overdue ? "text-sm text-destructive" : "text-sm"
                        }
                      >
                        Связано с проведенными платежами:{" "}
                        {rub(r.matched_amount)}
                        {r.overdue ? " · Срок обещания прошел" : ""}
                      </p>
                    )}
                    {r.deadline && (
                      <div className="text-sm bg-muted p-3 rounded">
                        Повторное предъявление не ранее:{" "}
                        {dt(r.deadline.earliest)}. Предельный срок:{" "}
                        {dt(
                          r.deadline.confirmed
                            ? r.deadline.confirmed_date
                            : r.deadline.latest,
                        )}{" "}
                        ({r.deadline.confirmed ? "проверен" : "предварительный"}
                        ).<p className="text-xs mt-1">{r.deadline.basis}</p>
                      </div>
                    )}
                    {r.progress && (
                      <div className="border rounded p-3 text-sm">
                        <p>
                          По связанным платежам: {rub(r.progress.linked_paid)} ·
                          Просрочено по соглашению:{" "}
                          {rub(r.progress.overdue_amount)}
                        </p>
                        {r.progress.rows.map((x: Row, i: number) => (
                          <p key={i}>
                            {dt(x.date)} · к оплате {rub(x.amount)} · остаток{" "}
                            {rub(x.remaining)}
                          </p>
                        ))}
                      </div>
                    )}
                    {!r.progress && r.data.schedule?.length > 0 && (
                      <div className="text-sm">
                        {r.data.schedule.map((s: Row, i: number) => (
                          <p key={i}>
                            {dt(s.date)} — {rub(s.amount)}
                          </p>
                        ))}
                      </div>
                    )}
                    {r.kind === "court" && canEdit && (
                      <Button
                        size="sm"
                        variant="outline"
                        onClick={() => {
                          setForm({
                            record_id: r.id,
                            occurred_at: "",
                            known_on: today(),
                            confirmed: false,
                          });
                          setModal("bki");
                        }}
                      >
                        Подготовить событие 2.6 в БКИ
                      </Button>
                    )}
                  </article>
                ))}
              {!detail.records.some((r: Row) =>
                recordKinds.includes(r.kind),
              ) && (
                <p className="py-8 text-center text-muted-foreground text-sm">
                  Пока нет записей
                </p>
              )}
              {tab === "finance" && (
                <div className="overflow-x-auto">
                  <h2 className="font-semibold mb-3">
                    Проведенные платежи CRM
                  </h2>
                  <table className="w-full text-sm">
                    <thead>
                      <tr className="border-b text-left">
                        <th className="p-2">Дата</th>
                        <th>Сумма</th>
                        <th>Основной долг</th>
                        <th>Проценты</th>
                        <th>Пени</th>
                      </tr>
                    </thead>
                    <tbody>
                      {detail.payments.map((p: Row) => (
                        <tr key={p.id} className="border-b">
                          <td className="p-2">{dt(p.payment_date)}</td>
                          <td>{rub(p.amount)}</td>
                          <td>{rub(p.principal_part)}</td>
                          <td>{rub(p.interest_part)}</td>
                          <td>{rub(p.penalty_part)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </section>
          )}
          {tab === "documents" && (
            <section className="space-y-4">
              <div className="flex gap-2">
                {canEdit && (
                  <>
                    <Button onClick={beginDoc}>Сформировать документ</Button>
                    <Button
                      variant="outline"
                      onClick={() => {
                        setForm({});
                        setUpload(null);
                        setModal("upload");
                      }}
                    >
                      Загрузить документ
                    </Button>
                  </>
                )}
              </div>
              <p className="text-xs text-muted-foreground">
                Каждая версия хранится отдельно со снимком данных и контрольной
                суммой. Подтверждение подачи регистрируется в соответствующей
                записи.
              </p>
              {detail.documents.map((d: Row) => (
                <div
                  key={d.id}
                  className="flex items-center justify-between gap-3 border-b py-3"
                >
                  <div>
                    <p className="text-sm font-medium">
                      №{d.id} · {d.name}
                    </p>
                    <p className="text-xs text-muted-foreground">
                      {dt(d.created_at)} ·{" "}
                      {d.metadata.original_location || "Электронная копия"}
                      {d.metadata.state === "generated_draft"
                        ? " · Сформированный проект"
                        : ""}
                    </p>
                  </div>
                  <Button
                    variant="outline"
                    size="sm"
                    disabled={busy}
                    onClick={() => download(d.id)}
                  >
                    Скачать
                  </Button>
                </div>
              ))}
              {!detail.documents.length && (
                <p className="text-muted-foreground py-8 text-center">
                  Документы еще не добавлены
                </p>
              )}
            </section>
          )}
          {tab === "bki" && (
            <section className="space-y-4">
              <p className="text-sm text-muted-foreground">
                Судебное событие создается из проверенной записи на вкладке
                «Суд». Отправка выполняется через существующий обмен БКИ.
              </p>
              {isAdmin && <LoanNbkiOperation loanId={detail.loan_id} />}
              {isAdmin && (
                <Button asChild variant="outline">
                  <Link
                    to={`/office/bki?org=${detail.org_id}&bureau=nbki&section=operations`}
                  >
                    Открыть обмен БКИ
                  </Link>
                </Button>
              )}
              {detail.bki.map((e: Row) => (
                <div key={e.id} className="border rounded p-4 text-sm">
                  <p>
                    Событие №{e.event_id} · {e.event_name} ·{" "}
                    {dt(e.event_occurred_at)}
                  </p>
                  <p className="mt-2">
                    НБКИ: {statusText(e.nbki.status)}
                    {e.okb ? ` · ОКБ: ${statusText(e.okb.status)}` : ""}
                  </p>
                </div>
              ))}
              {!detail.bki.length && (
                <p className="text-sm text-muted-foreground">
                  Судебных событий пока нет.
                </p>
              )}
            </section>
          )}
          {tab === "audit" && (
            <section className="space-y-3">
              {detail.audit.map((a: Row) => (
                <details key={a.id} className="border-b pb-3 text-sm">
                  <summary className="cursor-pointer">
                    {dt(a.created_at)} · {a.user_name || "Система"} ·{" "}
                    {(
                      {
                        create: "Дело создано",
                        case_update: "Изменено дело",
                        bankruptcy: "Банкротство",
                        document_generated: "Сформирован документ",
                        document_upload: "Загружен документ",
                        court_bki: "Создано событие БКИ",
                        task_create: "Создана задача",
                        task_update: "Изменена задача",
                      } as Row
                    )[a.action] ||
                      kinds[a.action.replace("record_", "")] ||
                      a.action}
                  </summary>
                  <pre className="text-xs whitespace-pre-wrap break-all mt-3 bg-muted p-3 rounded">
                    {JSON.stringify(
                      { before: a.before_data, after: a.after_data },
                      null,
                      2,
                    )}
                  </pre>
                </details>
              ))}
            </section>
          )}
        </>
      ) : (
        <>
          <div className="grid gap-3 grid-cols-2 lg:grid-cols-4">
            {[
              [
                "В работе",
                workspace.cases.filter((c: Row) => c.id && c.stage !== "closed")
                  .length,
              ],
              ["Просроченные задачи", late],
              [
                "На сегодня",
                tasks.filter((t: Row) => t.due_on === today()).length,
              ],
              [
                "Без заведенного дела",
                workspace.cases.filter((c: Row) => !c.id).length,
              ],
            ].map(([label, n]) => (
              <div
                key={String(label)}
                className="border rounded-lg p-4 bg-card"
              >
                <p className="text-xs text-muted-foreground">{label}</p>
                <p className="text-2xl font-semibold mt-2">{n}</p>
              </div>
            ))}
          </div>
          <div className="flex flex-wrap gap-2 border-b pb-3">
            {Object.entries({
              today: "Сегодня",
              all: "Все дела",
              court: "Суд",
              execution: "Исполнение",
              bankruptcy: "Банкротство",
              settlement: "Соглашения",
              calendar: "Календарь",
            }).map(([k, label]) => (
              <Button
                key={k}
                size="sm"
                variant={view === k ? "default" : "ghost"}
                onClick={() => setView(k)}
              >
                {label}
              </Button>
            ))}
          </div>
          <div className="flex flex-wrap gap-3">
            <Input
              className="max-w-sm"
              placeholder="ФИО или номер договора"
              aria-label="Поиск дела"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
            />
            <select
              aria-label="Организация"
              className={selectClass + " max-w-xs"}
              value={org}
              onChange={(e) => setOrg(e.target.value)}
            >
              <option value="">Все доступные организации</option>
              {workspace.organizations.map((o: Row) => (
                <option key={o.id} value={o.id}>
                  {o.name}
                </option>
              ))}
            </select>
            {loanId && (
              <Button variant="outline" onClick={() => setParams({})}>
                Снять фильтр договора
              </Button>
            )}
          </div>
          {(view === "today" || view === "calendar") && (
            <section>
              <h2 className="font-semibold mb-3">
                {view === "today" ? "Требуют внимания" : "Предстоящие задачи"}
              </h2>
              {tasks
                .filter((t: Row) => view === "calendar" || t.due_on <= today())
                .map((t: Row) => (
                  <button
                    key={t.id}
                    className="flex w-full text-left gap-4 border-b p-3 hover:bg-muted/60"
                    onClick={() => setParams({ case: String(t.case_id) })}
                  >
                    <span
                      className={
                        "text-sm min-w-24 " +
                        (t.due_on < today() ? "text-destructive" : "")
                      }
                    >
                      {dt(t.due_on)}
                    </span>
                    <span className="flex-1">
                      <span className="block text-sm font-medium">
                        {t.title}
                      </span>
                      <span className="text-xs text-muted-foreground">
                        {t.member_name} · {t.contract_no}
                      </span>
                    </span>
                    <Icon name="ChevronRight" size={16} />
                  </button>
                ))}
              {!tasks.some(
                (t: Row) => view === "calendar" || t.due_on <= today(),
              ) && (
                <p className="text-sm text-muted-foreground border rounded p-6">
                  Нет задач на выбранный период. Проверьте новые договоры и
                  следующие действия ниже.
                </p>
              )}
            </section>
          )}
          <div className="overflow-x-auto rounded-lg border">
            <table className="w-full text-sm">
              <thead className="bg-muted/60">
                <tr className="text-left">
                  {[
                    "Должник / договор",
                    "Просрочка",
                    "Основной долг",
                    "Стадия",
                    "Следующее действие",
                    "",
                  ].map((h, i) => (
                    <th key={i} className="p-3 font-medium whitespace-nowrap">
                      {h}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {filtered.map((r: Row) => (
                  <tr key={r.loan_id} className="border-t hover:bg-muted/30">
                    <td className="p-3">
                      <p className="font-medium">{r.member_name}</p>
                      <p className="text-xs text-muted-foreground">
                        {r.contract_no} · {r.org_name}
                      </p>
                      {r.bankruptcy_data && (
                        <Badge variant="secondary" className="mt-1">
                          Банкротство
                        </Badge>
                      )}
                    </td>
                    <td className="p-3 whitespace-nowrap">
                      {r.overdue_days} дн.
                      <p className="text-xs text-muted-foreground">
                        {rub(r.overdue_amount)}
                      </p>
                    </td>
                    <td className="p-3 whitespace-nowrap">{rub(r.balance)}</td>
                    <td className="p-3">
                      {r.stage ? stages[r.stage] : "Не взят в работу"}
                      <p className="text-xs text-muted-foreground">
                        {r.owner_name}
                      </p>
                    </td>
                    <td className="p-3 max-w-xs">
                      <p>{r.next_action || "—"}</p>
                      <p
                        className={
                          "text-xs " +
                          (r.next_date &&
                          r.next_date < today() &&
                          r.stage !== "closed"
                            ? "text-destructive"
                            : "text-muted-foreground")
                        }
                      >
                        {dt(r.next_date)}
                      </p>
                    </td>
                    <td className="p-3">
                      <Button
                        size="sm"
                        variant="outline"
                        disabled={busy || (!r.id && !canEdit)}
                        onClick={() => openCase(r)}
                      >
                        {r.id ? "Открыть" : "Взять в работу"}
                      </Button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            {!filtered.length && (
              <div className="p-10 text-center text-muted-foreground">
                Дела не найдены
                {user?.role === "lawyer"
                  ? " — проверьте назначение организаций у администратора"
                  : ""}
                .
              </div>
            )}
          </div>
        </>
      )}
      <Dialog open={!!modal} onOpenChange={(v) => !busy && !v && setModal("")}>
        <DialogContent className="max-w-3xl max-h-[90vh] overflow-y-auto">
          <DialogHeader>
            <DialogTitle>
              {
                (
                  {
                    record: form.id
                      ? "Изменить запись"
                      : `Добавить: ${kinds[form.kind] || ""}`,
                    bankruptcy: "Банкротство пайщика",
                    update: "Состояние дела",
                    task: "Новая задача",
                    upload: "Загрузить документ",
                    generate: "Сформировать проект документа",
                    bki: "Судебное событие БКИ",
                    access: "Доступ юриста к организациям",
                  } as Row
                )[modal]
              }
            </DialogTitle>
          </DialogHeader>
          <form
            className="space-y-5"
            onSubmit={(e) => {
              e.preventDefault();
              save();
            }}
          >
            {modal === "record" ? (
              <>
                <FormFields
                  fields={[
                    { key: "title", label: "Название записи" },
                    {
                      key: "status",
                      label: "Статус",
                      options: states[form.kind],
                    },
                    {
                      key: "occurred_on",
                      label: "Дата действия / факта",
                      type: "date",
                    },
                    {
                      key: "due_on",
                      label: "Следующий контроль",
                      type: "date",
                    },
                    { key: "amount", label: "Сумма, ₽", type: "number" },
                  ]}
                  value={form}
                  set={setForm}
                  detail={detail || undefined}
                />
                <div className="border-t pt-4">
                  <FormFields
                    fields={recordFields[form.kind] || []}
                    value={form.data || {}}
                    set={(data) => setForm({ ...form, data })}
                    detail={detail || undefined}
                  />
                </div>
              </>
            ) : modal === "access" ? (
              <>
                <Label>Пользователь с ролью «Юрист»</Label>
                <select
                  className={selectClass}
                  value={form.user_id}
                  onChange={(e) =>
                    setForm({
                      user_id: e.target.value,
                      org_ids: workspace.access
                        .filter(
                          (a: Row) => String(a.user_id) === e.target.value,
                        )
                        .map((a: Row) => a.org_id),
                    })
                  }
                >
                  <option value="">Выберите юриста</option>
                  {workspace.users
                    .filter((u: Row) => u.role === "lawyer")
                    .map((u: Row) => (
                      <option key={u.id} value={u.id}>
                        {u.name}
                      </option>
                    ))}
                </select>
                <p className="text-sm text-muted-foreground">
                  Создать пользователя можно в администрировании. Доступ по
                  умолчанию закрыт.
                </p>
                {workspace.organizations.map((o: Row) => (
                  <label className="flex gap-2 text-sm" key={o.id}>
                    <input
                      type="checkbox"
                      checked={(form.org_ids || []).includes(o.id)}
                      onChange={(e) =>
                        setForm({
                          ...form,
                          org_ids: e.target.checked
                            ? [...form.org_ids, o.id]
                            : form.org_ids.filter((x: number) => x !== o.id),
                        })
                      }
                    />
                    {o.name}
                  </label>
                ))}
              </>
            ) : (
              <>
                <FormFields
                  fields={inputFields}
                  value={form}
                  set={setForm}
                  detail={detail || undefined}
                />
                {modal === "upload" && (
                  <Input
                    aria-label="Файл документа"
                    type="file"
                    accept=".pdf,.docx,.png,.jpg,.jpeg,.txt"
                    onChange={(e) => setUpload(e.target.files?.[0] || null)}
                  />
                )}
              </>
            )}
            {modal === "generate" && (
              <Button
                type="button"
                variant="outline"
                disabled={busy}
                onClick={async () => {
                  setBusy(true);
                  try {
                    const data = await get<Row>("calculation", {
                      case_id: detail!.id,
                    });
                    setForm((prev) => ({
                      ...prev,
                      ...data,
                      calculation_confirmed: false,
                    }));
                  } catch (e) {
                    toast({
                      title: "Расчет требует проверки",
                      description: (e as Error).message,
                      variant: "destructive",
                    });
                  } finally {
                    setBusy(false);
                  }
                }}
              >
                Подставить проверенный расчет CRM на сегодня
              </Button>
            )}
            {modal === "generate" && (
              <p className="text-sm text-muted-foreground">
                Проверьте дату, состав требований, начисления и приложения.
                Сформированный проект сохраняется в «Документах»; подача
                регистрируется отдельно.
              </p>
            )}
            {modal === "bki" && (
              <p className="text-sm text-muted-foreground">
                Время вводится с часовым поясом: например,
                2026-11-30T14:30:00+03:00. Будет создано событие в очереди
                обмена после проверки XML. Это не подтверждение приема бюро.
              </p>
            )}
            <div className="flex justify-end gap-2 border-t pt-4">
              <Button
                type="button"
                variant="outline"
                disabled={busy}
                onClick={() => setModal("")}
              >
                Отмена
              </Button>
              <Button type="submit" disabled={busy}>
                {busy
                  ? "Сохранение…"
                  : modal === "generate"
                    ? "Сформировать"
                    : "Сохранить"}
              </Button>
            </div>
          </form>
        </DialogContent>
      </Dialog>
    </div>
  );
}
