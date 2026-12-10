import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { makeTrainTrip, makeTrip } from '../../test/fixtures';
import { TripOption } from '../TripOption/TripOption';
import { TripInfo } from './TripInfo';

describe('TripInfo', () => {
  it('по расписанию: номер, дата · багаж, времена, города', () => {
    render(<TripInfo trip={makeTrip()} baggageCount={2} />);
    expect(screen.getByText('SU 1148')).toBeInTheDocument();
    expect(screen.getByText('22 августа · 2 чемодана')).toBeInTheDocument();
    expect(screen.getByText(/08:40/)).toBeInTheDocument();
    expect(screen.getByText(/12:25/)).toBeInTheDocument();
    expect(screen.getByText('Москва, SVO')).toBeInTheDocument();
    expect(screen.getByText('● По расписанию')).toBeInTheDocument();
    expect(screen.getByText(/Расписание внесено организатором/)).toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'Яндекс.Расписания' })).not.toBeInTheDocument();
    expect(screen.getByText(/обновлено 1 августа, 13:00/)).toBeInTheDocument();
    expect(screen.queryByRole('button')).not.toBeInTheDocument();
    expect(document.querySelector('.lucide-plane')).not.toBeNull();
  });

  it('данные поставщика: ссылка на Яндекс.Расписания и время обновления', () => {
    render(<TripInfo trip={makeTrip({ source: 'provider' })} />);
    expect(screen.getByText(/Данные предоставлены сервисом/)).toBeInTheDocument();
    const link = screen.getByRole('link', { name: 'Яндекс.Расписания' });
    expect(link).toHaveAttribute('href', 'https://rasp.yandex.ru/');
    expect(link).toHaveAttribute('target', '_blank');
    expect(link).toHaveAttribute('rel', 'noopener noreferrer');
    expect(screen.getByText(/обновлено 1 августа, 13:00/)).toBeInTheDocument();
  });

  it('задержка: расчётное время и зачёркнутое плановое', () => {
    const trip = makeTrip({
      estimated_arrival: '2026-08-22T13:10:00+03:00',
      effective_arrival: '2026-08-22T13:10:00+03:00',
    });
    render(<TripInfo trip={trip} />);
    expect(screen.getByText('● Задержан')).toBeInTheDocument();
    expect(screen.getByText(/13:10/)).toHaveClass('late');
    expect(screen.getByText(/12:25/).closest('s')).not.toBeNull();
    expect(screen.getByText(/Расписание внесено организатором/)).toBeInTheDocument();
  });

  it('status=delayed без расчётного времени: «Задержан», без зачёркнутого времени', () => {
    render(<TripInfo trip={makeTrip({ status: 'delayed' })} />);
    expect(screen.getByText('● Задержан')).toBeInTheDocument();
    expect(screen.getByText(/12:25/).closest('s')).toBeNull();
    expect(screen.getAllByText(/12:25/)).toHaveLength(1);
  });

  it('status=delayed, расчётное совпадает с плановым: без зачёркнутого времени', () => {
    const trip = makeTrip({ status: 'delayed', estimated_arrival: '2026-08-22T12:25:00+03:00' });
    render(<TripInfo trip={trip} />);
    expect(screen.getByText('● Задержан')).toBeInTheDocument();
    expect(screen.getAllByText(/12:25/)).toHaveLength(1);
    expect(document.querySelector('s')).toBeNull();
  });

  it('раньше срока: «Прилетит раньше», новое время обычным цветом, плановое зачёркнуто', () => {
    const trip = makeTrip({
      estimated_arrival: '2026-08-22T12:05:00+03:00',
      effective_arrival: '2026-08-22T12:05:00+03:00',
    });
    render(<TripInfo trip={trip} />);
    expect(screen.getByText('● Прилетит раньше')).toHaveClass('success');
    expect(screen.queryByText(/Задержан/)).not.toBeInTheDocument();
    expect(screen.getByText(/12:05/)).not.toHaveClass('late');
    expect(screen.getByText(/12:25/).closest('s')).not.toBeNull();
  });

  it('landed и cancelled важнее задержки и раннего прилёта', () => {
    const late = {
      estimated_arrival: '2026-08-22T13:10:00+03:00',
      effective_arrival: '2026-08-22T13:10:00+03:00',
    };
    const { unmount } = render(<TripInfo trip={makeTrip({ ...late, status: 'landed' })} />);
    expect(screen.getByText('● Прилетел')).toHaveClass('success');
    expect(screen.queryByText(/Задержан/)).not.toBeInTheDocument();
    unmount();

    const early = {
      estimated_arrival: '2026-08-22T12:05:00+03:00',
      effective_arrival: '2026-08-22T12:05:00+03:00',
    };
    render(<TripInfo trip={makeTrip({ ...early, status: 'cancelled' })} />);
    expect(screen.getByText('● Отменён')).toHaveClass('error');
    expect(screen.queryByText(/раньше/)).not.toBeInTheDocument();
  });

  it('прилёт на следующие сутки — «+1», кнопка правки', async () => {
    const onEdit = vi.fn();
    const trip = makeTrip({
      scheduled_departure: '2026-08-22T22:40:00+03:00',
      scheduled_arrival: '2026-08-23T01:10:00+03:00',
      effective_arrival: '2026-08-23T01:10:00+03:00',
    });
    render(<TripInfo trip={trip} onEdit={onEdit} />);
    expect(screen.getByText('+1')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'Изменить рейс' }));
    expect(onEdit).toHaveBeenCalledOnce();
  });

  it('поезд: иконка, вокзалы, «Отправление/Прибытие» и статусы по режиму', () => {
    const { unmount } = render(<TripInfo trip={makeTrainTrip()} />);
    expect(screen.getByRole('region', { name: 'Рейс 001А' })).toBeInTheDocument();
    expect(screen.getByText('Москва, MOW-LEN')).toBeInTheDocument();
    expect(screen.getByText('Санкт-Петербург, SPB-MOS')).toBeInTheDocument();
    expect(screen.getByText('Отправление')).toHaveClass('srOnly');
    expect(screen.getByText('Прибытие')).toHaveClass('srOnly');
    expect(screen.getByText('● По расписанию')).toBeInTheDocument();
    expect(document.querySelector('.lucide-train-front')).not.toBeNull();
    unmount();

    render(<TripInfo trip={makeTrainTrip({ status: 'departed' })} />);
    expect(screen.getByText('● Отправился')).toBeInTheDocument();
  });

  it('поезд прибыл и прибывает раньше — формулировки поезда', () => {
    const { unmount } = render(<TripInfo trip={makeTrainTrip({ status: 'landed' })} />);
    expect(screen.getByText('● Прибыл')).toBeInTheDocument();
    unmount();

    render(
      <TripInfo
        trip={makeTrainTrip({
          estimated_arrival: '2026-08-23T08:05:00+03:00',
          effective_arrival: '2026-08-23T08:05:00+03:00',
        })}
      />,
    );
    expect(screen.getByText('● Прибудет раньше')).toBeInTheDocument();
  });
});

describe('TripOption', () => {
  it('номер и маршрут', () => {
    render(<TripOption trip={makeTrip()} onClick={() => {}} />);
    expect(screen.getByRole('button', { name: /SU 1148/ })).toBeInTheDocument();
    expect(screen.getByText('08:40 SVO → 12:25 GDZ')).toBeInTheDocument();
  });

  it('поезд: номер без форматирования авиарейса и станции', () => {
    render(<TripOption trip={makeTrainTrip()} withDate onClick={() => {}} />);
    expect(screen.getByRole('button', { name: /001А · 22 августа/ })).toBeInTheDocument();
    expect(screen.getByText('23:40 MOW-LEN → 08:20 SPB-MOS +1')).toBeInTheDocument();
    expect(document.querySelector('.lucide-train-front')).not.toBeNull();
  });
});
