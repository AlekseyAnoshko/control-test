# Control Test на Альт Рабочая станция К с внешней точкой Huawei

Протокол установки от 20 декабря 2026 года · Dell G3 3590 · ветка `basealt-ext-wifi`

**Результат.** Телефон Xiaomi 12 подключился к сети `control-test`, получил от ноутбука адрес `10.10.10.165` и открыл тест по IP. Вход по имени `test.int` пока не подтверждён. Для занятия используйте **http://10.10.10.1:8000/**.

Этот документ описывает установленную на Dell систему. Исходники на ноутбуке взяты из [astra-ext-wifi](https://github.com/AlekseyAnoshko/control-test/tree/437097bfdd4b9096aa7f85990e4ae17bbd188252). Локальные файлы установки шлюза для Альта в этот коммит не входят. Одного клонирования этой ветки пока недостаточно для установки с нуля.

## Как начать занятие на подготовленном Dell

1. Подключить питание Huawei и Ethernet-кабель к Dell. В меню GRUB выбрать Альт. По умолчанию загружается Windows 10.
2. Войти в KDE. Профиль Ethernet и системные службы шлюза настроены на автоматический запуск. После установки шлюза их запуск при перезагрузке отдельно не проверяли.
3. Нажать «Запустить тестирование». Панель преподавателя доступна по адресу http://10.10.10.1:8000/teacher.
4. Загрузить GIFT, проверить число вопросов, время и размер группы. Перед показом QR-кода убедиться, что он соответствует текущим параметрам Wi-Fi Huawei.
5. Попросить студентов подключиться к `control-test` и открыть http://10.10.10.1:8000/ в браузере.
6. После завершения скачать DOCX **до сброса, остановки или перезагрузки**. Состояние теста хранится в памяти. Ярлык «Остановить тестирование» останавливает веб-сервис. DHCP и DNS продолжают работать.

## Система и сеть

| Компонент | Установленная конфигурация |
| --- | --- |
| ОС | Альт Рабочая станция К 11.5, p11, x86_64, KDE, Python 3.12.13 |
| Накопители | AHCI, корневой раздел и EFI Альта на NVMe WD SN740, файл подкачки 8 ГиБ. Общий NTFS-диск доступен в `/home/data` по обращению |
| Точка | Huawei AirEngine 5761-11, FAT / Bridging, VLAN 1, управление https://10.10.10.201/ |
| Сеть студентов | Ethernet `enp3s0`, профиль `Control-Test-LAN`, адрес `10.10.10.1/24` |
| Внешняя сеть | Встроенный Wi-Fi `wlp4s0`, маршрут по умолчанию и SSH во время установки |
| DHCP | `10.10.10.10` – `10.10.10.199`, аренда 1 час. Адрес Huawei вне пула |
| Шлюз и DNS студентов | `10.10.10.1`, локальные записи `test.int` и `control-test.test` |
| Веб-сервис | FastAPI и Uvicorn, один процесс, `10.10.10.1:8000` |

При переносе на другой ноутбук сначала сверить имена интерфейсов. В одной сети студентов должен работать один DHCP-сервер. Не подключать одновременно два шлюза с адресом `10.10.10.1`.

## Что установили

Команды ниже фиксируют этапы установки. На работающем Dell повторять их не требуется. Пользователь уже имеет доступ к sudo с паролем. На этой системе для файлов в `/etc/sudoers.d/` проверка `visudo -c` потребовала режим `0400`.

### Пакеты и Ethernet

```bash
sudo apt-get update
sudo apt-get install git-core python3 python3-module-pip python3-module-virtualenv dnsmasq nftables curl tcpdump
```

NetworkManager и dnsmasq уже присутствовали. Штатный `dnsmasq.service` был отключён. Для учебной сети создан отдельный экземпляр. Профиль ниже создают только при его отсутствии.

```bash
sudo nmcli connection add type ethernet ifname enp3s0 con-name Control-Test-LAN \
  ipv4.method manual ipv4.addresses 10.10.10.1/24 ipv4.never-default yes \
  ipv4.route-metric 900 ipv6.method disabled connection.autoconnect yes \
  connection.autoconnect-priority 100
sudo nmcli connection up Control-Test-LAN
```

После активации основной маршрут остался на Wi-Fi. Веб-интерфейс Huawei через Ethernet ответил HTTP 301.

### Приложение и ярлыки

Рабочий каталог на Dell — `~/git/control-test-gateway`. При первоначальной установке в локальную ветку Альта перенесли файлы из `origin/astra-ext-wifi` через `git restore --staged --worktree`. Повтор этой операции может затереть местные изменения. Перед синхронизацией с GitHub проверить `git status --short` и сохранить локальные правки.

Из каталога с исходниками от обычного пользователя выполнили следующие команды.

```bash
cd ~/git/control-test-gateway
python3 -m virtualenv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python deploy/install_desktop.py
```

Установщик создал `~/.config/systemd/user/control-test-web.service` и ярлыки `control-test-start.desktop`, `control-test-stop.desktop` на рабочем столе KDE. Автозапуск веб-сервера при входе отключён.

### Шлюз Альта

На Dell в `deploy/basealt/gateway.json` использованы следующие параметры.

```json
{
  "ap_interface": "enp3s0",
  "wan_interface": "wlp4s0",
  "address": "10.10.10.1/24",
  "dhcp_start": "10.10.10.10",
  "dhcp_end": "10.10.10.199",
  "mode": "block-ai",
  "web_port": 8000,
  "dns_servers": ["1.1.1.1", "8.8.8.8"],
  "astra_hiddify": true,
  "management_ip": "10.10.10.201"
}
```

Поле `astra_hiddify` унаследовано от генератора Astra. Наличие этого флага не подтверждает установку Hiddify на Dell.

```bash
.venv/bin/python deploy/gateway.py --config deploy/basealt/gateway.json --output deploy/basealt/generated
sudo dnsmasq --test --conf-file="$PWD/deploy/basealt/generated/dnsmasq.conf"
sudo nft -c -f deploy/basealt/generated/gateway.nft
```

Обе проверки прошли. Затем на Dell запустили локальный `sudo ./deploy/basealt/install-gateway.sh`. Установщик использовал пути Альта `/sbin/dnsmasq` и `/sbin/nft`.

| Служба | Результат установки |
| --- | --- |
| `control-test-firewall.service` | Включена, активна. Таблица `inet control_test`, IPv4 forwarding включён |
| `control-test-dnsmasq.service` | Включена, активна. Конфигурация `/etc/control-test-dnsmasq.conf`, аренды `/var/lib/misc/control-test-dnsmasq.leases` |
| `control-test-web.service` | Пользовательская служба, запуск вручную или ярлыком |

## Если страница не открывается

Выполнять от пользователя, установившего ярлыки. В SSH-сеансе при наличии запущенного пользовательского менеджера systemd можно указать его шину явно.

```bash
export XDG_RUNTIME_DIR="/run/user/$(id -u)"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
ip -br address show enp3s0
systemctl is-active control-test-firewall.service control-test-dnsmasq.service
systemctl --user status control-test-web.service --no-pager
```

Если веб-сервер остановлен, запустить его командой `systemctl --user start control-test-web.service`. Если работает IP, но не имя, проверить DNS на телефоне. Во время установки dnsmasq слушал `10.10.10.1:53`, выдавал клиентам этот DNS и содержал запись `test.int`. Причина сбоя на телефоне пока не установлена.

## Границы проверки

- Подтверждено подключение одного телефона. Нагрузочный тест с аудиторией не проводился. Доступ в интернет и полнота доменной фильтрации на Dell отдельно не проверялись.
- USB-монитор разрывов связи не применяется к Huawei. Аренда DHCP не подтверждает текущее присутствие студента в Wi-Fi.
- Переключение интерфейса студента между русским, английским и китайским подготовлено в [отдельной ветке](https://github.com/AlekseyAnoshko/control-test/tree/codex/student-languages). Установка переводов на Dell не подтверждена.

## Отдельный эксперимент с Legion

На Dell с 32 ГиБ ОЗУ и GTX 1650 с 4 ГиБ видеопамяти собран Legion `f6beadd9` с CUDA 12.9 и Rust 1.99.1. Для линковки потребовался пакет `nvidia-cuda-devel-static`. Исполняемый файл — `/usr/local/bin/legion`, модели Q4_K_M — в `~/ai-models/control-test/`.

Модели запускали по очереди на `127.0.0.1:8086` с контекстом 4096 и одним запросом одновременно. Для 4B применяли `--compute-headroom 512M`. На одной синтетической сводке 2B ответила за 9,53 с, 4B — за 12,52 с. Автозапуск Legion и интеграция с отчётами не настроены. Исследование качества отложено до накопления реальных протоколов.
