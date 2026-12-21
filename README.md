<p align="center">
  <img src="docs/banner.png" alt="Mizou IPTV Bouquet" width="100%" />
</p>

<p align="center">
  <img src="docs/icon.png" alt="Mizou IPTV Bouquet Icon" width="96" />
</p>

# Mizou IPTV Bouquet (Enigma2 Plugin)

بلوقن احترافي لأجهزة **Enigma2** لتحويل وإدارة عدة باقات **IPTV** (روابط **M3U** أو **Xtream Codes**) مع تحديث دوري، وربط تلقائي ببلوقن **EPG Pro Mizou1984**، وتحميل تلقائي لشعارات القنوات (**Picons**)، وواجهة ويب مدمجة لإدخال البيانات بسهولة من الكمبيوتر!

---

## المميزات الرئيسية

- **واجهة الباقات الرئيسية**: عند الدخول للبلوقن تظهر لك مباشرة قائمة الباقات/السيرفرات المضافة مع عدد القنوات وتاريخ آخر تحديث.
- **إضافة سيرفر بسهولة (الزر الأخضر)**: حقول مرتبة تحت بعضها:
  1. رابط السيرفر والهوست (`Server URL / Host`)
  2. اسم المستخدم (`Username`)
  3. كلمة المرور (`Password`)
  *(مع دعم خيار رابط M3U مباشر أيضاً)*
- **إدخال البيانات من الكمبيوتر (الزر الأزرق)**: يفتح خادم ويب مدمج على `http://<IP_الرسيفر>:8099` لإدخال السيرفرات والكلمات بسهولة عبر لوحة مفاتيح الكمبيوتر أو الهاتف.
- **زر MENU للإعدادات**: تعديل مشغل البث (`4097 / 5002 / 5001 / 1`)، تقسيم الباقات، التحديث الدوري (`Cron`)، مسار وربط **EPG Pro Mizou1984**، مسار وطريقة تسمية الشعارات (**Picons**)، ومنفذ واجهة الكمبيوتر.
- **متوافق مع Python 2 و Python 3** (OpenATV, OpenPLi, Pure2, OpenViX, BlackHole).

---

## التثبيت السريع عبر Telnet / SSH

```sh
wget -qO- https://raw.githubusercontent.com/mizouh1984/Mizou-IPTV-Bouquet/main/installer.sh | sh
```

أو تحميل ملف `.ipk` مباشرة من صفحة [Releases](https://github.com/mizouh1984/Mizou-IPTV-Bouquet/releases) وتثبيته عبر:

```sh
opkg install /tmp/enigma2-plugin-extensions-mizouiptvbouquet_2.1.0_all.ipk
```

بعد التثبيت أعد تشغيل واجهة Enigma2 (`Restart GUI`).

---

## أزرار الريموت داخل البلوقن

| الزر | الوظيفة |
| --- | --- |
| **OK** | تحديث الباقة المحددة + EPG Pro Mizou1984 + الشعارات |
| **الأخضر (Green)** | إضافة سيرفر Xtream Codes أو رابط M3U جديد |
| **الأصفر (Yellow)** | تعديل بيانات الباقة المحددة |
| **الأزرق (Blue)** | تشغيل واجهة الكمبيوتر (`http://<BOX_IP>:8099`) |
| **MENU** | فتح شاشة الإعدادات الكاملة |
| **الأحمر (Red)** | حذف الباقة المحددة |

---

## النشر والتحديث على GitHub

1. ارفع محتويات هذا المجلد إلى مستودعك `https://github.com/mizouh1984/Mizou-IPTV-Bouquet`.
2. لإنشاء نسخة `.ipk` تلقائياً عبر GitHub Actions، أنشئ Tag للإصدار:
   ```sh
   git tag v2.1.0
   git push origin v2.1.0
   ```
3. سيتم بناء ملف `.ipk` وإرفاقه تلقائياً في صفحة **Releases**.

---

## الترخيص

منشور تحت رخصة **MIT** — تطوير: **Mizou1984**.
