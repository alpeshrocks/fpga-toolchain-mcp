`timescale 1ns / 1ps
module hidden_tb;
    reg  [7:0] data;
    wire [3:0] count;
    integer    errors = 0;
    integer    i;
    integer    k;
    integer    expected;

    popcount dut (.data(data), .count(count));

    initial begin
        for (i = 0; i < 256; i = i + 1) begin
            data = i[7:0];
            #1;
            expected = 0;
            for (k = 0; k < 8; k = k + 1)
                expected = expected + data[k];
            if (count !== expected[3:0]) begin
                $display("FAIL: data=%b count=%0d expected=%0d at t=%0t", data, count, expected, $time);
                errors = errors + 1;
            end
        end
        if (errors == 0) $display("PASS: popcount");
        $finish;
    end
endmodule
