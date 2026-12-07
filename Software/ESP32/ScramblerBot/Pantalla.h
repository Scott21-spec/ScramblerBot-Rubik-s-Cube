#pragma once
#include <Arduino.h>
#include <Wire.h>

// Backpack PCF8574: P0=RS, P1=RW, P2=E, P3=luz, P4..P7=D4..D7.
namespace Pantalla {
constexpr int SDA_PIN = 1;
constexpr int SCL_PIN = 2;
constexpr int COLUMNAS = 16;
constexpr uint32_t TIEMPO_AVISO = 5000;
uint8_t direccion = 0;
uint32_t avisoDesde = 0;
bool avisoTemporal = false;

void pulso(uint8_t valor) {
  if (!direccion) return;
  Wire1.beginTransmission(direccion);
  Wire1.write(valor | 0x08);
  Wire1.write(valor | 0x0C);
  Wire1.write(valor | 0x08);
  if (Wire1.endTransmission() != 0) direccion = 0;
}

void enviar(uint8_t valor, bool dato = false) {
  pulso((valor & 0xF0) | dato);
  pulso((valor << 4) | dato);
}

void linea(uint8_t fila, const char* texto) {
  enviar(fila == 0 ? 0x80 : 0xC0);
  for (int columna = 0; columna < COLUMNAS; ++columna) {
    enviar(*texto ? *texto++ : ' ', true);
  }
}

void mostrar(const char* arriba, const char* abajo = "", bool temporal = false) {
  if (!direccion) return;
  linea(0, arriba);
  linea(1, abajo);
  avisoTemporal = temporal;
  avisoDesde = millis();
}

void reposo() { mostrar("ScramblerBot", "       :)"); }

void actualizar() {
  if (avisoTemporal && millis() - avisoDesde >= TIEMPO_AVISO) reposo();
}

void iniciar() {
  if (!Wire1.begin(SDA_PIN, SCL_PIN, 100000)) {
    Serial.println("LCD: no se pudo iniciar I2C.");
    return;
  }
  Wire1.setTimeOut(10);
  uint8_t encontrada = 0;
  int candidatos = 0;
  for (uint8_t addr = 0x08; addr <= 0x77; ++addr) {
    Wire1.beginTransmission(addr);
    if (Wire1.endTransmission() != 0) continue;
    Serial.printf("LCD I2C: dispositivo en 0x%02X\n", addr);
    if ((addr >= 0x20 && addr <= 0x27) || (addr >= 0x38 && addr <= 0x3F)) {
      encontrada = addr;
      ++candidatos;
    }
  }
  if (candidatos != 1) {
    Serial.println("LCD: se esperaba un unico backpack PCF8574 en GPIO 1/2.");
    return;
  }
  direccion = encontrada;
  delay(50);
  pulso(0x30);
  delay(5);
  pulso(0x30);
  delay(1);
  pulso(0x30);
  pulso(0x20);
  enviar(0x28);
  enviar(0x0C);
  enviar(0x06);
  enviar(0x01);
  delay(2);
  for (uint8_t ancho = 1; ancho < 5; ++ancho) {
    enviar(0x40 | (ancho << 3));
    for (int fila = 0; fila < 8; ++fila) enviar((0x1F << (5 - ancho)) & 0x1F, true);
  }
  reposo();
}

void progreso(const char* modo, int hechos, int total) {
  if (total <= 0 || hechos < 0 || hechos > total) return;
  char arriba[32];
  int longitud = snprintf(arriba, sizeof(arriba), "%s %d/%d", modo, hechos, total);
  if (longitud > COLUMNAS) {
    const int anchoModo = max(0, static_cast<int>(strlen(modo)) + COLUMNAS - longitud);
    snprintf(arriba, sizeof(arriba), "%.*s %d/%d", anchoModo, modo, hechos, total);
  }
  char barra[COLUMNAS + 1] = {};
  int pixeles = static_cast<long>(hechos) * COLUMNAS * 5 / total;
  for (int i = 0; i < COLUMNAS; ++i) {
    const int ancho = constrain(pixeles - i * 5, 0, 5);
    barra[i] = ancho == 5 ? 0xFF : ancho == 0 ? '-' : ancho;
  }
  mostrar(arriba, barra);
}
}
