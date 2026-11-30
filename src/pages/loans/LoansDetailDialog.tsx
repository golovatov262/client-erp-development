import { Link } from "react-router-dom";
import { useEffect, useState } from "react";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import Icon from "@/components/ui/icon";
import DataTable, { Column } from "@/components/ui/data-table";
import api, { LoanDetail, LoanPayment, ScheduleItem, Organization } from "@/lib/api";
import { useToast } from "@/hooks/use-toast";
import { QRCodeSVG } from "qrcode.react";
import { buildPaymentQRString } from "@/lib/payment-qr";
import LoanCollateralTab from "./LoanCollateralTab";
import NbkiContractFields from "./NbkiContractFields";
import LoanNbkiOperation from "./LoanNbkiOperation";

const fmt = (n: number) => new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 2 }).format(n) + " ₽";
const fmtDate = (d: string) => { if (!d) return ""; const p = d.split("-"); return p.length === 3 ? `${p[2]}.${p[1]}.${p[0]}` : d; };

const statusLabel: Record<string, string> = { active: "Активен", overdue: "Просрочен", closed: "Закрыт", holiday: "Кредитные каникулы", holiday_pending: "Кредитные каникулы", pending: "Ожидается", paid: "Оплачен", partial: "Частично оплачен" };
const statusVariant = (s: string) => {
  if (s === "active" || s === "paid") return "default";
  if (s === "overdue") return "destructive";
  if (s === "partial") return "warning";
  if (s === "holiday" || s === "holiday_pending") return "secondary";
  return "secondary";
};

interface LoansDetailDialogProps {
  open: boolean;
  onOpenChange: (v: boolean) => void;
  detail: LoanDetail | null;
  isAdmin: boolean;
  isManager: boolean;
  orgs?: Organization[];
  onPayment: () => void;
  onEarlyRepay: () => void;
  onEditPayment: (payment: LoanPayment) => void;
}

const LoanDocumentsContent = ({ loan }: { loan: LoanDetail }) => {
  const [certFrom, setCertFrom] = useState(loan.start_date || "");
  const [certTo, setCertTo] = useState(new Date().toISOString().slice(0, 10));
  const [certLoading, setCertLoading] = useState<"pdf" | "docx" | null>(null);
  const [closureLoading, setClosureLoading] = useState<"pdf" | "docx" | null>(null);
  const { toast } = useToast();

  const downloadCertificate = async (format: "pdf" | "docx") => {
    if (!certFrom || !certTo) { toast({ title: "Укажите период", variant: "destructive" }); return; }
    if (certFrom > certTo) { toast({ title: "Дата начала позже даты окончания", variant: "destructive" }); return; }
    setCertLoading(format);
    try {
      await api.export.download("loan_certificate", loan.id, format, { date_from: certFrom, date_to: certTo });
      toast({ title: "Справка скачана" });
    } catch {
      toast({ title: "Ошибка формирования справки", variant: "destructive" });
    } finally {
      setCertLoading(null);
    }
  };

  const downloadClosure = async (format: "pdf" | "docx") => {
    setClosureLoading(format);
    try {
      await api.export.download("loan_closure", loan.id, format);
      toast({ title: "Справка скачана" });
    } catch {
      toast({ title: "Ошибка формирования справки", variant: "destructive" });
    } finally {
      setClosureLoading(null);
    }
  };

  return (
    <div className="space-y-2">
      <div className="rounded-md border px-3 py-2">
        <div className="flex flex-wrap items-end gap-2">
          <div className="min-w-48 flex-1 self-center text-sm font-medium">Справка о выплаченных процентах за период</div>
          <div className="w-[136px]">
            <Label className="text-xs">С</Label>
            <Input type="date" value={certFrom} onChange={e => setCertFrom(e.target.value)} className="h-8 px-2 text-xs" />
          </div>
          <div className="w-[136px]">
            <Label className="text-xs">По</Label>
            <Input type="date" value={certTo} onChange={e => setCertTo(e.target.value)} className="h-8 px-2 text-xs" />
          </div>
          <div className="flex gap-1.5">
            <Button size="sm" variant="outline" onClick={() => downloadCertificate("pdf")} disabled={!!certLoading} className="h-8 px-3" aria-label="Скачать справку о процентах в PDF">PDF</Button>
            <Button size="sm" variant="outline" onClick={() => downloadCertificate("docx")} disabled={!!certLoading} className="h-8 px-3" aria-label="Скачать справку о процентах в DOCX">DOCX</Button>
          </div>
        </div>
      </div>
      {loan.status === "closed" && (
        <div className="rounded-md border px-3 py-2">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="text-sm font-medium">Справка о погашении займа</div>
            <div className="flex gap-1.5">
              <Button size="sm" variant="outline" onClick={() => downloadClosure("pdf")} disabled={!!closureLoading} className="h-8 px-3" aria-label="Скачать справку о погашении в PDF">PDF</Button>
              <Button size="sm" variant="outline" onClick={() => downloadClosure("docx")} disabled={!!closureLoading} className="h-8 px-3" aria-label="Скачать справку о погашении в DOCX">DOCX</Button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};

const LoanPaymentQR = ({ detail, orgs }: { detail: LoanDetail; orgs?: Organization[] }) => {
  const [showQR, setShowQR] = useState(false);
  if (detail.status === "closed" || !detail.org_id || !orgs) return null;
  const org = orgs.find(o => o.id === detail.org_id);
  if (!org || !org.rs || !org.bik || !org.bank_name) return null;
  const qrString = buildPaymentQRString({
    name: org.name,
    personalAcc: org.rs,
    bankName: org.bank_name,
    bik: org.bik,
    corrAcc: org.ks || "",
    payeeINN: org.inn || "",
    kpp: org.kpp || "",
    lastName: detail.member_name,
    purpose: `Оплата займа по договору ${detail.contract_no}. ${detail.member_name}`,
    sum: detail.monthly_payment,
  });
  return (
    <div className="mt-2">
      <button
        className="flex items-center gap-1.5 text-xs text-primary hover:underline py-1"
        onClick={() => setShowQR(!showQR)}
      >
        <Icon name="QrCode" size={13} />
        {showQR ? "Скрыть QR" : "QR для оплаты"}
      </button>
      {showQR && (
        <div className="mt-2 p-3 bg-white rounded-lg border flex flex-col items-center gap-2">
          <QRCodeSVG value={qrString} size={160} level="M" />
          <div className="text-xs text-muted-foreground text-center">Отсканируйте в мобильном банке</div>
        </div>
      )}
    </div>
  );
};

const LoansDetailDialog = (props: LoansDetailDialogProps) => {
  const { open, onOpenChange, detail, isAdmin, isManager } = props;
  const [bkiEnabled, setBkiEnabled] = useState(true);
  const [bkiToggleSaving, setBkiToggleSaving] = useState(false);
  const { toast } = useToast();

  useEffect(() => { setBkiEnabled(detail?.bki_enabled !== false); }, [detail?.id, detail?.bki_enabled]);

  const toggleBkiParticipation = async (enabled: boolean) => {
    if (!detail) return;
    setBkiToggleSaving(true);
    try {
      await api.loans.setBkiEnabled(detail.id, enabled);
      setBkiEnabled(enabled);
      toast({ title: enabled ? "Договор включён в выгрузки БКИ" : "Договор исключён из выгрузок БКИ",
        description: enabled ? "Новые выгрузки будут учитывать договор." : "Существующие черновики помечены как исключённые." });
    } catch (e) {
      toast({ title: "Не удалось изменить участие в БКИ", description: String(e), variant: "destructive" });
    } finally { setBkiToggleSaving(false); }
  };

  if (!detail) return null;

  const scheduleCols: Column<ScheduleItem>[] = [
    { key: "period_no", label: "№" },
    { key: "payment_date", label: "Дата", render: (s: ScheduleItem) => fmtDate(s.payment_date) },
    { key: "payment_amount", label: "Платёж", render: (s: ScheduleItem) => fmt(s.payment_amount) },
    { key: "principal_amount", label: "Осн. долг", render: (s: ScheduleItem) => fmt(s.principal_amount) },
    { key: "interest_amount", label: "Проценты", render: (s: ScheduleItem) => fmt(s.interest_amount) },
    { key: "balance_after", label: "Остаток", render: (s: ScheduleItem) => fmt(s.balance_after) },
    { key: "status", label: "Статус", render: (s: ScheduleItem) => {
      const debt = (s.status === "partial" || s.status === "overdue") ? s.payment_amount - (s.paid_amount ?? 0) : 0;
      return (
        <div className="flex flex-col gap-0.5">
          <Badge variant={statusVariant(s.status) as "default"|"destructive"|"secondary"|"warning"} className="text-xs w-fit">{statusLabel[s.status] || s.status}</Badge>
          {debt > 0.01 && <span className="text-xs text-red-500 font-medium">−{fmt(debt)}</span>}
        </div>
      );
    }},
  ];

  const paymentCols: Column<LoanPayment>[] = [
    { key: "payment_date", label: "Дата", render: (p: LoanPayment) => fmtDate(p.payment_date) },
    { key: "amount", label: "Сумма", render: (p: LoanPayment) => fmt(p.amount) },
    { key: "principal_part", label: "Осн. долг", render: (p: LoanPayment) => fmt(p.principal_part) },
    { key: "interest_part", label: "Проценты", render: (p: LoanPayment) => fmt(p.interest_part) },
    { key: "penalty_part", label: "Штрафы", render: (p: LoanPayment) => p.penalty_part > 0 ? fmt(p.penalty_part) : "—" },
    { key: "description", label: "Примечание", render: (p: LoanPayment) => <span className="text-xs text-muted-foreground">{p.description || "—"}</span> },
    { key: "id", label: "", render: (p: LoanPayment) => (isAdmin || isManager) ? (
      <button type="button" title="Редактировать платёж" onClick={() => props.onEditPayment(p)} className="p-1 rounded hover:bg-muted">
        <Icon name="Pencil" size={14} />
      </button>
    ) : null },
  ];

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-6xl max-h-[90vh] overflow-y-auto">
        <DialogHeader className="flex flex-row items-start justify-between">
          <div>
            <DialogTitle>{detail.contract_no}</DialogTitle>
            <div className="text-sm text-muted-foreground mt-1">{detail.member_name}</div>
          </div>
          <Badge variant={statusVariant(detail.status) as "default"|"destructive"|"secondary"|"warning"}>{statusLabel[detail.status] || detail.status}</Badge>
        </DialogHeader>

        <div className="grid md:grid-cols-3 gap-4">
          <Card><CardHeader className="pb-2"><CardTitle className="text-sm">Сумма займа</CardTitle></CardHeader><CardContent><div className="text-2xl font-bold">{fmt(detail.amount)}</div></CardContent></Card>
          <Card><CardHeader className="pb-2"><CardTitle className="text-sm">Остаток</CardTitle></CardHeader><CardContent><div className="text-2xl font-bold">{fmt(detail.balance)}</div></CardContent></Card>
          <Card><CardHeader className="pb-2"><CardTitle className="text-sm">Ежемесячный платёж</CardTitle></CardHeader><CardContent><div className="text-2xl font-bold">{fmt(detail.monthly_payment)}</div><LoanPaymentQR detail={detail} orgs={props.orgs} /></CardContent></Card>
        </div>

        {detail.status === "holiday" && detail.holiday_start && detail.holiday_end && (
          <div className="flex items-center gap-2 px-3 py-2 bg-blue-50 border border-blue-200 rounded-lg text-sm">
            <Icon name="Umbrella" size={16} className="text-blue-600 shrink-0" />
            <span className="text-blue-800 font-medium">Кредитные каникулы:</span>
            <span className="text-blue-700">{fmtDate(detail.holiday_start)} — {fmtDate(detail.holiday_end)} ({detail.holiday_months} мес.)</span>
          </div>
        )}

        <div className="grid md:grid-cols-4 gap-2 text-sm">
            <div><span className="text-muted-foreground">Ставка:</span> <span className="font-medium">{detail.rate}%</span></div>
            <div><span className="text-muted-foreground">Срок:</span> <span className="font-medium">{detail.term_months} мес.</span></div>
            <div><span className="text-muted-foreground">Начало:</span> <span className="font-medium">{fmtDate(detail.start_date)}</span></div>
            <div><span className="text-muted-foreground">Окончание:</span> <span className="font-medium">{fmtDate(detail.end_date)}</span></div>
        </div>

        {detail.psk_calculation && <div className="rounded-md border px-3 py-2 text-sm">
          <div className="font-medium">{detail.psk_calculation.status === "cross_checked" ? "ПСК по исходным условиям CRM" : "Предварительный расчёт ПСК — не использовать для выгрузки"}: {detail.psk_calculation.percent.toFixed(3)}% годовых · {fmt(detail.psk_calculation.amount)}</div>
          <div className="text-xs text-muted-foreground mt-1">{detail.psk_calculation.status === "cross_checked" ? "Сопоставлена с историческим расчетом 1С" : "Требуется проверка первоначальных условий"}. {detail.psk_calculation.note}. Штрафы за просрочку не включены.</div>
        </div>}

        {detail.nbki_purpose_confirmation && <div className="rounded-md border px-3 py-2 text-sm">
          <span className="font-medium">Цель займа: {detail.nbki_purpose_confirmation.purpose === "consumer" ? "потребительская" : detail.nbki_purpose_confirmation.purpose === "business" ? "предпринимательская" : "не определена"}</span>
          <div className="text-xs text-muted-foreground mt-1">{detail.nbki_purpose_confirmation.note}</div>
        </div>}

        {detail.nbki_terms && <div className="rounded-md border px-3 py-2 text-sm">
          <div className="font-medium">Коды сделки НБКИ: тип {detail.nbki_terms.deal_code ?? "—"} · вид займа {detail.nbki_terms.kind_code ?? "—"} · цель {detail.nbki_terms.purpose_code ?? "—"}</div>
          <div className="mt-1 text-xs text-muted-foreground">Источник классификации: {detail.nbki_terms.basis.startsWith("operator_") ? "уточнение владельца" : "разовый перенос из исторической выгрузки"}. Денежные показатели берутся из CRM.</div>
        </div>}

        {detail.nbki_uid && <div className="rounded-md border px-3 py-2 text-sm">
          <span className="text-muted-foreground">УИД НБКИ: </span><span className="break-all font-mono">{detail.nbki_uid}</span>
          <div className="text-xs text-muted-foreground">{detail.nbki_acceptance_basis === "operator_assumed" ? "События учтены по указанию; квитанция НБКИ отсутствует" : detail.nbki_acceptance_basis === "ticket2_unverified" ? "Есть квитанция НБКИ; подпись не проверена" : "Нет квитанции о приеме"}</div>
        </div>}

        {(isAdmin || isManager) && (
          (detail.status === "active" || detail.status === "overdue") && <div className="flex flex-wrap gap-2">
            <Button size="sm" onClick={props.onPayment}><Icon name="DollarSign" size={14} className="mr-1" />Внести платёж</Button>
            <Button size="sm" onClick={props.onEarlyRepay}><Icon name="Zap" size={14} className="mr-1" />Досрочное погашение</Button>
          </div>
        )}

        <Tabs defaultValue="schedule">
          <TabsList>
            <Button variant="outline" size="sm" asChild><Link to={`/office/collections?loan=${detail.id}`}>Взыскание</Link></Button>
            <TabsTrigger value="schedule">График</TabsTrigger>
            <TabsTrigger value="payments">Платежи</TabsTrigger>
            <TabsTrigger value="collateral">Обеспечение</TabsTrigger>
            {(isAdmin || isManager) && <TabsTrigger value="nbki">БКИ</TabsTrigger>}
            {(isAdmin || isManager) && <TabsTrigger value="docs">Справки</TabsTrigger>}
          </TabsList>

          <TabsContent value="schedule">
            <DataTable columns={scheduleCols} data={detail.schedule || []} />
          </TabsContent>

          <TabsContent value="payments">
            <DataTable columns={paymentCols} data={detail.payments || []} />
          </TabsContent>

          <TabsContent value="collateral">
            <LoanCollateralTab loanId={detail.id} />
          </TabsContent>

          {(isAdmin || isManager) && <TabsContent value="nbki" className="space-y-3">
            <div className="flex items-center justify-between gap-4 rounded-md border p-3">
              <div><div className="text-sm font-medium">Участвует в выгрузках БКИ</div><div className="text-xs text-muted-foreground">При выключении договор исключается из очередей, проверок готовности и формирования новых файлов.</div></div>
              <div className="flex shrink-0 items-center gap-2"><span className="text-xs text-muted-foreground">{bkiEnabled ? "Включено" : "Выключено"}</span><Switch checked={bkiEnabled} disabled={bkiToggleSaving} onCheckedChange={toggleBkiParticipation} aria-label="Участие договора в выгрузках БКИ" /></div>
            </div>
            <p className="text-sm text-muted-foreground">Персональные сведения заёмщика подставляются из карточки пайщика, условия и события — из договора, платежей и графика CRM. Исторические сведения источников показываются отдельно; приём файла подтверждается квитанцией конкретного бюро.</p>
            <NbkiContractFields loanId={detail.id} />
            {(isAdmin || isManager) && <LoanNbkiOperation key={detail.id} loanId={detail.id} />}
            {detail.nbki_1c_facts ? <>
              <div className="rounded-md border p-3 text-sm">
                <div className="font-medium">{detail.nbki_1c_facts.event_type} · {new Date(detail.nbki_1c_facts.event_time).toLocaleString("ru-RU")}</div>
                <div className="mt-1 text-muted-foreground">УИД {detail.nbki_1c_facts.uid} · строка {detail.nbki_1c_facts.source_row_num} отчёта 1С · SHA-256 {detail.nbki_1c_facts.source_sha256.slice(0, 12)}…</div>
              </div>
              <div className="grid gap-2 text-sm sm:grid-cols-2">
                {Object.entries(detail.nbki_1c_facts.indicators).sort(([a], [b]) => Number(a) - Number(b)).map(([column, field]) => (
                  <div key={column} className="rounded border px-3 py-2"><div className="text-xs text-muted-foreground">{field.code} · колонка {column}</div><div className="break-words">{field.value}</div></div>
                ))}
              </div>
            </> : <p className="text-sm text-muted-foreground">Сопоставленных показателей 1С для этого договора пока нет.</p>}
          </TabsContent>}

          {(isAdmin || isManager) && (
            <TabsContent value="docs">
              <LoanDocumentsContent loan={detail} />
            </TabsContent>
          )}
        </Tabs>
      </DialogContent>
    </Dialog>
  );
};

export default LoansDetailDialog;
