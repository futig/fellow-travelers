// Файл входит только в конфигурацию nginx внутри образа, вне каталога статики.
const mapsKey = process.env.VITE_YANDEX_MAPS_API_KEY?.trim() ?? '';
const geocoderKey = process.env.YANDEX_GEOCODER_API_KEY?.trim() ?? '';
const keyPattern = /^[a-zA-Z0-9_-]{0,128}$/;
if (!keyPattern.test(mapsKey)) {
  throw new Error('Недопустимый формат VITE_YANDEX_MAPS_API_KEY');
}
if (!keyPattern.test(geocoderKey)) {
  throw new Error('Недопустимый формат YANDEX_GEOCODER_API_KEY');
}
const geocoder = geocoderKey || mapsKey;
process.stdout.write(`set $maps_key "${mapsKey}";\nset $geocoder_key "${geocoder}";\n`);
