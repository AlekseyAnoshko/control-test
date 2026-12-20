# Astra Linux · USB Wi-Fi

Встроенный wlp3s0 принимает интернет, USB AICSemi wlx001d43501e71 раздаёт сеть студентам. Наблюдатель получает события через iw и wpa_supplicant.

SSID control-test. Шлюз и DNS 10.10.10.1/24, тест http://test.int:8000/. Пул 10.10.10.100–10.10.10.250, аренда 1 час. Смена ветки Git сама по себе не переключает сеть ноутбука.

## USB-точка

Настройка NetworkManager и установка наблюдателя описаны в [DEPLOYMENT.md](DEPLOYMENT.md). Образец /etc/control-test/wifi.json находится в deploy/astra. Адрес 10.10.10.201 входит в USB-пул. Перед возвратом к USB отключите Huawei и профиль Control-Test-LAN, чтобы адрес шлюза принадлежал только USB.

## Воспроизведение конфигурации

```bash
python3 deploy/gateway.py --config deploy/gateway.json.example --output build/gateway
```

Генератор создаёт gateway.nft и dnsmasq.conf без изменения системы. В примере оставлены DNS и список доменов из репозитория. Сверьте их с локальными дополнениями до установки. Полная копия файлов ноутбука и пароли в Git не переносились.

Для варианта Hiddify используйте файлы deploy/astra вместо одноимённых базовых служб deploy/. Пути установки на Astra Linux:

- gateway.nft → /etc/control-test/gateway.nft
- dnsmasq.conf → /etc/control-test-dnsmasq.conf
- control-test-firewall → /usr/local/sbin/control-test-firewall, владелец root, режим 0755
- два .service и .timer → /etc/systemd/system/

Требуются IPv4 forwarding, nftables, dnsmasq и NetworkManager. Таймер обновляет vpn_proxy_ports из sing-box каждые три секунды. При существующем наборе он не перечитывает ACL. Для смены интерфейса используйте миграцию. Правила разрешают путь через tun0 и прямой выход wlp3s0. Фильтр частных адресов применяется к wlp3s0. Веб-приложение и формат тестов описаны в [DEPLOYMENT.md](DEPLOYMENT.md).
