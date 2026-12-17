import type {BkiCoverage} from '@/lib/api';
import {Button} from '@/components/ui/button';

export const periodDate = (value?:string|null) => value ? value.slice(0,10).split('-').reverse().join('.') : 'не установлена';
const labels:Record<string,string> = {needs_action:'Есть невыгруженные / отклонённые',waiting:'В работе / ожидается ответ',excluded:'Есть исключённые события',accepted:'Приём подтверждён',superseded:'Заменены корректировкой',empty:'Нет зарегистрированных событий'};
export default function BkiPeriodCoverage({data,onPeriod}:{data?:BkiCoverage;onPeriod:(from:string,to:string)=>void}) {
 if(!data)return null;
 const outstanding=data.months.reduce((sum,m)=>sum+m.new+m.rejected,0);
 return <section aria-label="Контроль периодов выгрузки" className="rounded-lg border p-4 space-y-3">
  <h3 className="font-semibold">Контроль периодов выгрузки</h3>
  <p>Не выгружено или требует исправления: <strong>{outstanding}</strong>. Учёт ведётся отдельно для текущей организации и бюро.</p>
  <p className="text-xs text-muted-foreground">Даты событий — по Москве. «В работе» включает подготовленные и отправленные пакеты без итогового приёма. Сводка учитывает зарегистрированные события CRM, включая прошлые периоды; архивные файлы показаны в истории. Диапазон дат файла не подтверждает полноту периода.</p>
  {data.undated>0&&<p className="text-amber-700">Без даты события: {data.undated}. Их нельзя отнести к периоду — проверьте список событий.</p>}
  {!data.months.length?<p>Зарегистрированных событий с датами пока нет.</p>:<div className="max-h-80 overflow-auto">
   <table className="w-full text-sm text-left"><thead><tr className="border-b"><th className="p-2">Месяц</th><th className="p-2">Не выгружено</th><th className="p-2">В работе</th><th className="p-2">Принято</th><th className="p-2">Отклонено</th><th className="p-2">Исключено</th><th className="p-2">Заменено корректировкой</th><th className="p-2">Состояние</th></tr></thead>
    <tbody>{data.months.map(m=><tr key={m.start} className="border-b"><td className="p-2 whitespace-nowrap"><Button size="sm" variant="link" onClick={()=>onPeriod(m.start,m.end)} aria-label={`Показать события за ${m.start.slice(0,7)}`}>{m.start.slice(0,7).split('-').reverse().join('.')}</Button></td><td className="p-2">{m.new}</td><td className="p-2">{m.waiting}</td><td className="p-2">{m.accepted}</td><td className="p-2">{m.rejected}</td><td className="p-2">{m.excluded}</td><td className="p-2">{m.superseded??0}</td><td className={`p-2 ${m.status==='needs_action'?'text-amber-700':''}`}>{labels[m.status]}</td></tr>)}</tbody>
   </table>
  </div>}
  <p className="text-xs text-muted-foreground">Нажмите месяц, чтобы открыть события. Принятые и включённые в действующий пакет события защищены от повторной отправки. Заменённые версии не отправляются повторно; приём корректировки учитывается отдельно по дате её создания. При позднем внесении операции сводка за прошлый месяц обновится.</p>
 </section>;
}
