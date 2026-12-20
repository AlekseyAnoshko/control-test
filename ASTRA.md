# Astra Linux · Huawei по Ethernet

Huawei AirEngine 5761-11 в режиме FAT / Bridging подключена к ens9. Встроенный wlp3s0 остаётся выходом в интернет. USB-монитор и автоматические штрафы за разрыв Wi-Fi отключены.

SSID control-test. Шлюз и DNS 10.10.10.1/24, тест http://test.int:8000/. Пул 10.10.10.10–10.10.10.199, аренда 1 час. Смена ветки Git сама по себе не переключает сеть ноутбука.

## Действующая установка

AirEngine 5761-11, Control-Test-AP01, V200R021C00SPC200. GE0 подключён напрямую, сервисный VLAN 1, Vlanif1 статический 10.10.10.201/24 вне пула. Управление https://10.10.10.201. Встроенный Wi-Fi имеет метрику 50. Профиль Control-Test-LAN.nmconnection предназначен только для выделенного Ethernet. На Huawei не включать раздачу DHCP в VLAN 1.

20.12.2026 на AAF-Note после миграции подтверждена аренда одного смартфона. Нагрузка 150 участников, изоляция клиентов, закрытие управления со стороны SSID, работа фильтрации и события отключений требуют отдельной проверки. Локальный firewall ноутбука не управляет трафиком между клиентами и точкой в одном VLAN.

## Переход со старого USB-профиля

Только для существующей установки с локальным Hiddify, активным таймером, работающим Control-Test-LAN и доступной Huawei. Отключите USB-адаптер. Выполнять вне занятия из локального терминала. На уже переведённой машине повторно не запускать.

```bash
sudo ./deploy/migrate-huawei.sh check
sudo ./deploy/migrate-huawei.sh apply
```

Сценарий восстановлен по терминальной сессии, адаптирован для сохранения других DHCP-пулов. Меняет текущие конфиги, сохраняет локальные домены, отключает control-test-wifi.service. Резерв в /var/backups/control-test-huawei. Для возврата выполните sudo ./deploy/migrate-huawei.sh rollback, затем подключите USB AP. Откат отключает автоподключение Control-Test-LAN. Не запускайте install_wifi_monitor.py для ens9.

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
