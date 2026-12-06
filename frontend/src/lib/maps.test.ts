import { describe, expect, it } from 'vitest';
import { yandexMapsUrl } from './maps';

describe('yandexMapsUrl', () => {
  it('по координатам — точка на карте', () => {
    expect(yandexMapsUrl({ address: 'Аэропорт', lat: 44.5622, lon: 38.0848 })).toBe(
      'https://yandex.ru/maps/?ll=38.0848%2C44.5622&pt=38.0848%2C44.5622&z=17&l=map',
    );
  });

  it('без координат — поиск по адресу', () => {
    expect(yandexMapsUrl({ address: 'Аэропорт Геленджик, выход № 3' })).toBe(
      `https://yandex.ru/maps/?text=${encodeURIComponent('Аэропорт Геленджик, выход № 3')}`,
    );
  });
});
