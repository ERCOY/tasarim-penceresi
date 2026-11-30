# Tasarım Penceresi

Blender'da hazırladığınız tasarımı telefon ya da tabletin kamerasında, **gerçek mekânın içinde ve olacağı yerde** gösterir.

- Telefon odada gezdikçe Blender kamerası da onunla birlikte hareket eder; telefonun gördüğü mekân Blender'da arka planda canlı görünür.
- Blender'daki nesneler telefonda, kamera görüntüsünün üzerinde görünür. Müşteri yalnız bakar, tasarımı değiştiremez.
- Konum, yere konan A4 konum kâğıtlarıyla kurulur (OpenCV ile bulunur). Kâğıtlar arasında gidip dönülerek ölçüm ortalanır.
- "Tasarımı İncele" ile tasarım telefona kaydedilir, bilgisayar olmadan da gezilebilir.

## İndirme

Hazır dosyalar **Releases** sayfasındadır:

| Dosya | Ne işe yarar |
|---|---|
| `TasarimPenceresi-Blender-1.0.0.zip` | Blender eklentisi |
| `TasarimPenceresi-Telefon-1.0.0.apk` | Android uygulaması |
| `Capa_A4_logolu.pdf` | Yazdırılacak konum kâğıdı (bu depoda da var) |
| `Kullanim_Kilavuzu.pdf` | Kullanım kılavuzu ([docs](docs/Kullanim_Kilavuzu.pdf)) |

## Gerekenler

- **Bilgisayar:** Windows 64 bit, Blender 4.2 ya da daha yenisi.
- **Telefon / tablet:** 64 bit Android 7.0+, ARCore destekli ve "AR için Google Play Hizmetleri" kurulabilen cihaz.
- **Tailscale** (ücretsiz), bilgisayarda ve telefonda: telefon, aynı evde de başka şehirde de bilgisayara aynı adresle bağlanır.

## Kısa kullanım

1. **Blender:** Edit › Preferences › Get Extensions › sağ üstteki ⌄ › **Install from Disk…** › zip dosyası.
   3B görünümde **N** › **Tasarım Penceresi** sekmesi.
2. **Telefon:** APK'yı telefona gönderip kurun, kamera iznini verin.
3. Konum kâğıdını A4'e **%100** ölçekte yazdırıp yere düz koyun (her oda için bir kâğıt). Dolu kare köşe yön içindir.
4. Blender'da **Bağlantıyı Başlat**; paneldeki adresi (Tailscale adresi, 100.… ile başlar) telefona yazıp **Bağlan**.
   Ayrıntı: aşağıdaki "Bağlantı (Tailscale)" bölümü.
5. **Kâğıt sayısı**nı ayarlayın. Kâğıtları sırayla ekleyin (telefonda yeşil çerçeve › **Ekle**), sonra ters sırayla
   tekrar ekleyin; kâğıtlar ölçümlerin ortalamasına oturur. Blender dosyasını kaydedin.
6. **Zemin Ekle** ile tasarımcıya özel zemin düzlemini oluşturun; nesneleri gerçek ölçüleriyle modelleyin.

Ayrıntılar: [Kullanım Kılavuzu](docs/Kullanim_Kilavuzu.pdf).

## Bağlantı (Tailscale)

Telefon, tasarımcının bilgisayarındaki Blender'a doğrudan bağlanır. [Tailscale](https://tailscale.com), iki cihazı internet
üzerinden şifreli, özel bir ağda buluşturan ücretsiz bir uygulamadır. Blender paneli bilgisayarın **Tailscale adresini**
gösterir; müşteri aynı evde de olsa başka bir şehirde de aynı adresi kullanır.

**Tasarımcı (bir kez)**
1. Tailscale'in Windows sürümünü kurup Google, Microsoft ya da GitHub hesabınızla giriş yapın.
2. Bilgisayarınızı müşteriyle paylaşın: Tailscale yönetim paneli › **Machines** › bilgisayarınız › **Share**; bağlantıyı
   müşteriye gönderin. Müşteri yalnız bu bilgisayarı görür.
3. İlk **Bağlantıyı Başlat**'ta Windows Güvenlik Duvarı sorarsa **Özel** ve **Genel** ağların ikisine de izin verin.

**Müşteri (bir kez)**
1. Telefona Play Store'dan Tailscale'i kurup kendi hesabıyla giriş yapın.
2. Tasarımcının gönderdiği paylaşım bağlantısını kabul edin.

**Her bağlantıda**
1. İki tarafta da Tailscale açık olsun.
2. Tasarımcı **Bağlantıyı Başlat**'a basar, paneldeki adresi kopyalayıp müşteriye iletir.
3. Müşteri adresi telefona yazıp **Bağlan**'a basar.

Panelde "Tailscale kapalı: yalnız aynı Wi-Fi'den bağlanılabilir" yazıyorsa bilgisayarda Tailscale çalışmıyordur; panel o
zaman ev ağı adresini gösterir. Telefon sürekli kamera görüntüsü gönderdiği için müşteri mümkünse Wi-Fi'de olmalı.
"Tasarımı İncele" ile telefona kaydedilen tasarım sonradan hiç bağlantı gerektirmez.

## Kaynaktan derleme

**Blender eklentisi** (`blender_addon/kamera_kopru`):

```powershell
blender --factory-startup --command extension build --source-dir blender_addon\kamera_kopru --output-dir dist
```

**Android uygulaması** (`android_app`, Android Studio ile ya da komut satırından; JDK 17+ ve Android SDK gerekir):

```powershell
cd android_app
.\gradlew.bat assembleRelease
```

APK: `android_app/app/build/outputs/apk/release/app-release.apk`. Sürüm, Android hata ayıklama anahtarıyla imzalanır;
dağıtım için kendi anahtarınızı `app/build.gradle.kts` içinde tanımlayın.

Not: Eklentideki `opencv_python_headless` paketi PyPI'daki resmî pakettir; boyutu küçültmek için içinden yalnız
kullanılmayan video kütüphanesi (`opencv_videoio_ffmpeg*.dll`) çıkarılmıştır.

## Lisans

GPL-3.0-or-later — bkz. [LICENSE](LICENSE).

Kullanılan kütüphaneler kendi lisanslarıyla gelir: OpenCV (Apache-2.0), ARCore SDK (Apache-2.0), OkHttp (Apache-2.0).

Geliştirenler: claude&ersdnz
