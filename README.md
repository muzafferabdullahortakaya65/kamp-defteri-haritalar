# Alaçık · internetsiz arazi haritaları

Alaçık (eski adıyla Kamp Defteri) uygulamasının il il, bölge bölge indirilen internetsiz harita paketleri.
Dosyalar "Releases" bölümünde durur; uygulama gerektiğinde buradan indirir.

Her il için dört dosya:
- `<il>_harita.pmtiles`: yollar, patikalar, dereler, yerleşimler (OpenStreetMap, Protomaps)
- `<il>_egri.pmtiles`: eş yükselti çizgileri
- `<il>_golge.pmtiles`: dağ gölgelendirmesi
- `<il>_dem.pmtiles`: 3B görünüm ve yükseklik için arazi verisi

Veri kaynakları ve lisanslar:
- Harita verisi © OpenStreetMap katkıcıları, ODbL 1.0 lisansıyla (https://www.openstreetmap.org/copyright). Protomaps derlemesi.
- Yükseklik: Mapterhorn (https://mapterhorn.com), Copernicus GLO-30 DEM © DLR e.V. 2010-2014 ve © Airbus Defence and Space GmbH 2014-2018, Copernicus Programı kapsamında ESA tarafından sağlanmıştır.

## 3. sürüm (v3): haritada olmayan dağ ve arazi yolları

OpenStreetMap'te dağ, orman ve yayla yollarının çoğu çizilmemiş. `v3` sürümündeki `<bölge>_harita.pmtiles` dosyalarına
bu yollar açık veriden eklendi (yedi ülke, 137 bölge). Eş yükselti ve yükseklik dosyaları `v2` sürümündekidir;
`paketler.json` içindeki `s` alanı hangi dosyanın hangi sürümde olduğunu söyler, `yol` alanı OSM'deki ve eklenen
arazi yolu uzunluğudur (km). Üretim betikleri: [uretim/v3](uretim/v3), iş akışı: `yollar3.yml`.

Eklenen çizgiler `roads` katmanında `kind=path`, `kind_detail=track`, `ek=1` (uydu görüntüsünden bulundu, yerinde
doğrulanmadı) ya da `ek=2` (TomTom) olarak durur. OSM'nin kendi yolları değiştirilmedi. Görüntüden yanlış bulunanlar
(dere yatağı, sırt çizgisi, tarla sınırı) araziye ve öteki kaynağa bakılarak elenir; yine de hata kalabilir.

Eklenen yolların kaynakları ve lisansları:
- Meta "Map With AI" (Open Mapping at Facebook), MIT lisansı (metni aşağıda): https://github.com/facebookmicrosites/Open-Mapping-At-Facebook
- Microsoft RoadDetections, ODbL 1.0: https://github.com/microsoft/RoadDetections
- TomTom verisi, Overture Maps Foundation üzerinden, ODbL 1.0: https://docs.overturemaps.org/attribution/ (© OpenStreetMap contributors, Overture Maps Foundation. Data from TomTom.)

Bu derlemenin tamamı Open Database License (ODbL) 1.0 ile sunulur: https://opendatacommons.org/licenses/odbl/1-0/

<details><summary>Meta verisinin lisans metni (MIT)</summary>

Copyright (c) 2019 Facebook, Inc. and its affiliates.

Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated documentation files (the "Software"), to deal in the Software without restriction, including without limitation the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and to permit persons to whom the Software is furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.

</details>
